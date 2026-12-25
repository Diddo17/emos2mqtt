import json
import logging
import os
import queue
import re
import signal
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import tinytuya
from tinytuya.core import command_types as CT

LOG = logging.getLogger('emos2mqtt')
BASE = 'emos2mqtt/ip310'
NODE = 'emos_ip310'
AVAIL = f'{BASE}/availability'
BOOL_DPS = {101, 104, 134, 138, 161, 240}
SWITCHES = {101: ('indicator', 'Status-LED'), 104: ('osd', 'Zeit-Wasserzeichen'),
            134: ('motion_alarm', 'Bewegungserkennung'), 161: ('tracking', 'Bewegungsverfolgung'),
            240: ('pir', 'PIR-Lichtautomatik')}
STATE_DPS = BOOL_DPS | {108, 158, 241}
PTZ = {'left': '6', 'right': '2'}


def valid(dp, val):
    if dp in BOOL_DPS:
        return type(val) is bool
    if dp == 108:
        return type(val) is str and val in ('0', '1', '2')
    if dp == 158:
        return type(val) is int and 20 <= val <= 100
    if dp == 241:
        return type(val) is int and 1 <= val <= 10
    if dp == 119:
        return type(val) is str and val in ('2', '6')
    if dp == 116:
        return val is True
    return False


class SafeDevice(tinytuya.Device):
    # Fail closed even if a future internal path tries to generate a query.
    def generate_payload(self, command, data=None, *args, **kwargs):
        if command == CT.HEART_BEAT:
            if data is not None or args or kwargs:
                raise ValueError("Invalid heartbeat")
            payload = super().generate_payload(command)
            if payload.cmd != CT.HEART_BEAT:
                raise ValueError("Invalid heartbeat command")
            if set(json.loads(payload.payload)) != {"gwId", "devId"}:
                raise ValueError("Invalid heartbeat payload")
            return payload
        if command != CT.CONTROL or not isinstance(data, dict) or len(data) != 1 or args or kwargs:
            raise ValueError('Blocked: only one explicit CONTROL datapoint is permitted')
        key, value = next(iter(data.items()))
        if not valid(int(key), value):
            raise ValueError('Blocked datapoint or value')
        return super().generate_payload(command, data)


def decode_command(name, text):
    if name in ('left', 'right', 'stop'):
        if text != 'PRESS':
            raise ValueError('Invalid button payload')
        return name, None
    if name not in {str(dp) for dp in STATE_DPS}:
        raise ValueError('Unknown command')
    dp = int(name)
    if dp in BOOL_DPS:
        if text not in ('ON', 'OFF'):
            raise ValueError('Invalid switch payload')
        val = text == 'ON'
    elif dp == 108:
        val = text
    elif dp == 241:
        # HA may serialize a whole slider step as e.g. "6.0". Never round.
        if not re.fullmatch(r'(?:[1-9]|10)(?:\.0+)?', text):
            raise ValueError('Invalid PIR sensitivity')
        val = int(text.split('.')[0])
    elif dp == 158:
        val = int(text)
        if val == 0:
            return 138, False
        if 1 <= val < 20:
            val = 20
    else:
        raise ValueError('Unknown datapoint')
    if not valid(dp, val):
        raise ValueError('Invalid datapoint value')
    return dp, val


def discovery():
    device = {'identifiers': [NODE], 'name': 'EMOS IP-310 TORCH Lokal',
              'manufacturer': 'EMOS', 'model': 'IP-310 TORCH', 'sw_version': 'emos2mqtt 0.1.2'}
    def make(kind, key, name, **extra):
        return (f'homeassistant/{kind}/{NODE}/{key}/config',
                dict(name=name, unique_id=f'{NODE}_{key}', device=device,
                     availability_topic=AVAIL, qos=0, **extra))
    yield make('light', 'floodlight', 'Flutlicht',
               command_topic=f'{BASE}/set/138', state_topic=f'{BASE}/state/138',
               brightness_command_topic=f'{BASE}/set/158', brightness_state_topic=f'{BASE}/state/158',
               brightness_scale=100, on_command_type='last', optimistic=False, retain=False)
    for dp, (key, name) in SWITCHES.items():
        yield make('switch', key, name, command_topic=f'{BASE}/set/{dp}',
                   state_topic=f'{BASE}/state/{dp}', optimistic=False, retain=False)
    yield make('number', 'pir_sensitivity', 'PIR-Empfindlichkeit',
               command_topic=f'{BASE}/set/241', state_topic=f'{BASE}/state/241',
               min=1, max=10, step=1, mode='slider', optimistic=False, retain=False)
    yield make('select', 'nightvision', 'Nachtsicht', command_topic=f'{BASE}/set/108',
               state_topic=f'{BASE}/state/108', options=['0','1','2'], optimistic=False, retain=False)
    for key, name in [('left','PTZ links'), ('right','PTZ rechts'), ('stop','PTZ Stopp')]:
        yield make('button', key, name, command_topic=f'{BASE}/set/{key}', payload_press='PRESS', retain=False)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    local_key = Path('/run/secrets/local_key').read_text(encoding='utf-8')
    password = Path('/run/secrets/mqtt_password').read_text(encoding='utf-8')
    if len(local_key.encode('utf-8')) != 16 or not password:
        raise SystemExit('Invalid local key length or empty MQTT password')
    d = SafeDevice(os.environ['CAMERA_ID'], os.environ['CAMERA_IP'], local_key, version=3.3)
    d.dev_type = 'device22'
    d.set_socketPersistent(True)
    d.set_socketTimeout(1)
    d.set_socketRetryLimit(1)
    d.set_sendRetryLimit(0)
    d.set_sendWait(0)
    commands = queue.Queue(maxsize=16)
    stop = threading.Event()
    connected = threading.Event()
    rediscover = threading.Event()
    camera_online = False
    next_heartbeat = 0.0
    last = {}
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='emos2mqtt-ip310', clean_session=True)
    client.username_pw_set(os.environ['MQTT_USER'], password)
    client.will_set(AVAIL, 'offline', qos=1, retain=True)
    client.reconnect_delay_set(1, 15)

    def on_connect(c, u, flags, reason, properties):
        if reason.is_failure:
            LOG.error('MQTT connection refused: %s', reason)
            return
        c.publish(AVAIL, 'offline', qos=1, retain=True)
        c.subscribe([(f'{BASE}/set/+', 0), ('homeassistant/status', 0)])
        connected.set()
        rediscover.set()
        LOG.info('MQTT connected')

    def on_disconnect(c, u, flags, reason, properties):
        connected.clear()
        LOG.warning('MQTT disconnected: %s', reason)

    def on_message(c, u, msg):
        if msg.topic == 'homeassistant/status':
            if msg.payload == b'online':
                rediscover.set()
            return
        if msg.retain or not connected.is_set() or not camera_online:
            return
        try:
            command = decode_command(msg.topic.rsplit('/', 1)[-1], msg.payload.decode('utf-8'))
            commands.put_nowait((time.monotonic(), command))
        except (ValueError, UnicodeError, queue.Full):
            LOG.warning('Invalid or excess MQTT command ignored')

    def publish_state(dp, val):
        text = ('ON' if val else 'OFF') if type(val) is bool else str(val)
        client.publish(f'{BASE}/state/{dp}', text, qos=1, retain=True)

    def sync_mqtt():
        if not connected.is_set():
            return
        for topic, payload in discovery():
            client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=1, retain=True)
        for dp in STATE_DPS:
            if dp in last:
                publish_state(dp, last[dp])
            else:
                client.publish(f'{BASE}/state/{dp}', b'' if dp == 158 else 'None', qos=1, retain=True)
        client.publish(AVAIL, 'online' if camera_online else 'offline', qos=1, retain=True)

    def accept(data):
        if not isinstance(data, dict) or 'Err' in data or 'Error' in data:
            return
        for key, val in data.get('dps', {}).items():
            try:
                dp = int(key)
            except (TypeError, ValueError):
                continue
            if dp in STATE_DPS and valid(dp, val):
                last[dp] = val
                if connected.is_set():
                    publish_state(dp, val)
                LOG.info('DP %s = %s (camera report)', dp, val)

    def write(dp, val):
        if not valid(dp, val):
            raise ValueError('Blocked write')
        result = d.set_value(dp, val, nowait=True)
        if isinstance(result, dict) and ('Err' in result or 'Error' in result):
            raise OSError('Camera write failed: ' + str(result.get('Err', 'unknown')))
        LOG.info('Sent DP %s = %s (not yet confirmed)', dp, val)
        accept(result)

    def execute(command):
        dp, val = command
        if dp in PTZ:
            try:
                write(119, PTZ[dp])
                stop.wait(0.7)
            finally:
                write(116, True)
        elif dp == 'stop':
            write(116, True)
        else:
            write(dp, val)

    def link_state(online):
        nonlocal camera_online
        if online == camera_online:
            return
        camera_online = online
        LOG.info('Camera TCP %s', 'connected' if online else 'disconnected')
        if not online:
            last.clear()
            while True:
                try:
                    commands.get_nowait()
                except queue.Empty:
                    break
        rediscover.set()

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    client.connect_async(os.environ['MQTT_HOST'], int(os.environ.get('MQTT_PORT', '1883')), keepalive=30)
    client.loop_start()
    LOG.info('Passive camera listener started; no status polls or DP scans')
    try:
        while not stop.is_set():
            if rediscover.is_set() and connected.is_set():
                rediscover.clear()
                sync_mqtt()
            try:
                stamp, command = commands.get_nowait()
            except queue.Empty:
                pass
            else:
                if camera_online and connected.is_set() and time.monotonic() - stamp <= 3:
                    try:
                        execute(command)
                    except Exception as exc:
                        LOG.warning('Command failed: %s', type(exc).__name__)
                        d.close()
                        link_state(False)
            try:
                if camera_online and d.socket is not None:
                    if time.monotonic() >= next_heartbeat:
                        result = d.heartbeat(nowait=True)
                        if isinstance(result, dict) and ("Err" in result or "Error" in result):
                            raise OSError("Heartbeat failed")
                        next_heartbeat = time.monotonic() + 20
                previous = d.socket
                data = d.receive()
                if previous is not None and d.socket is not previous:
                    link_state(False)
                link_state(d.socket is not None)
                accept(data)
                if d.socket is None:
                    stop.wait(2)
            except Exception as exc:
                LOG.warning('Camera receive failed: %s', type(exc).__name__)
                d.close()
                link_state(False)
                stop.wait(2)
    finally:
        d.close()
        if connected.is_set():
            try:
                client.publish(AVAIL, 'offline', qos=1, retain=True).wait_for_publish(timeout=2)
            except (RuntimeError, ValueError):
                pass
        client.disconnect()
        client.loop_stop()


if __name__ == '__main__':
    main()
