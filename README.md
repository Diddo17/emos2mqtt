# emos2mqtt

Local MQTT control bridge for the EMOS GoSmart IP-310 TORCH (H4065) camera,
with Home Assistant MQTT discovery. Unofficial community project, not
affiliated with EMOS or Tuya.

**Version:** 0.1.2 (experimental). The original bridge has been tested on
one camera with Tuya LAN protocol 3.3 and TinyTuya's `device22` mode, including
with the camera's internet access blocked. The PIR mapping is based on passive
reports during app changes on one H4065. MQTT handling was tested offline
with simulated devices. PIR writes, automatic illumination, other firmware
and new deployments of this generic Compose example need hardware validation.

## Important: back up recordings first

This camera has exhibited destructive behavior during conventional Tuya
status interrogation. A query involving null-valued datapoints was followed
by SD-card formatting and loss of recordings. Do not use generic status
queries or active datapoint scans against this model. Back up recordings and
settings before experimenting with any local integration.

This bridge deliberately avoids active DP queries. It receives reports,
sends a datapoint-free heartbeat every 20 seconds, and permits only individual
explicit control values from an allowlist. It does not expose a format or
factory-reset command. This is a risk reduction measure, not a guarantee of
safe behavior on other firmware or devices.

## Supported features

| Function | DP | Type / values |
|---|---:|---|
| Floodlight | 138 | Boolean |
| Floodlight brightness | 158 | Integer, 20–100 |
| Status LED | 101 | Boolean |
| Timestamp overlay | 104 | Boolean |
| Night vision | 108 | String, `0` auto, `1` off, `2` on |
| Motion detection setting | 134 | Boolean |
| PIR motion light setting | 240 | Boolean |
| PIR sensitivity | 241 | Integer, 1–10 |
| Motion tracking setting | 161 | Boolean |
| PTZ left / right | 119 | String, `6` / `2` |
| PTZ stop | 116 | Boolean, `true` |

Eleven MQTT entities are discovered automatically. The PIR switch and
motion detection switch configure the camera. Neither reports individual
motion events. The bridge sends no siren command and does not change any
camera settings on startup. Check existing camera scenes and automations
separately before testing. They may independently trigger a siren.
No PIR timer datapoint has been verified or added.

PTZ buttons send a 0.7-second movement pulse
followed by a stop command. Delivery of that stop command is best effort;
it cannot be guaranteed during a network failure. Test PTZ in a safe setting.

Video streaming is not part of this bridge. Use a separate ONVIF/RTSP
integration if supported by your camera.

## Upgrade from 0.1.1

Back up your existing `bridge.py` outside the build directory. Replace only
`bridge.py` and run `docker compose up -d --no-deps --build emos2mqtt`.
Keep your local Compose file, environment, ACL and secrets. The existing
example ACL covers both new topics and number discovery. The original nine
discovery IDs and raw night-vision options are unchanged. The label for DP 134
is now "Bewegungserkennung" and its existing ID is preserved.

## PIR setup

- Use the camera's automatic night mode and verify that IR is active in
  the dark. Check for any existing siren automation before a motion test.
- The last app setting may already be active even if HA shows unknown.
  Use the new switch to select ON explicitly if needed. Set sensitivity
  to a whole step from 1 to 10. Neither command changes DP 134 or 161.
- A camera report confirms the setting. Verify actual illumination and
  automatic shut-off in the dark with the floodlight initially off.
- MQTT commands under `emos2mqtt/ip310/` are `set/240` (`ON` or `OFF`) and
  `set/241` (1 to 10). Feedback arrives on `state/240` and `state/241`.
  Do not retain commands. Until a fresh report arrives, unknown is normal.

## Installation (Linux, Docker Compose v2)

Requirements:

- A paired, reachable IP-310 TORCH camera, its LAN IP address, device ID
  and 16-byte Tuya local key. Obtain your own credentials through a trusted
  method without active DP interrogation. Never post them in an issue.
- A reachable MQTT broker with authentication and Home Assistant's MQTT
  integration with discovery enabled (default prefix `homeassistant`).
- One bridge instance per MQTT broker/topic namespace in this release.

Download the repository files into a dedicated local directory. From a
Bash shell in that directory:

```bash
cp .env.example .env
id -u
id -g
```

Edit `.env`: replace all `REPLACE_WITH_...` placeholders with your own values,
and set `PUID` and `PGID` to the numeric IDs of your non-root user (the owner
of the secret files). The example defaults are not appropriate for every host.

Create a dedicated MQTT account on your broker. For Mosquitto with file-based
ACLs, merge the rules from `mosquitto-acl.example` into the existing ACL under
that user, preserving all other users. Reload the broker according to its
deployment. Do not replace its existing password or ACL files. Home Assistant's
MQTT account must also have access to the bridge topics and discovery topics.

Store the local key and MQTT password in separate local files, without
trailing newlines:

```bash
umask 077
mkdir -p secrets
chmod 700 secrets
read -r -s -p 'Camera local key: ' KEY; printf '\n'
printf '%s' "$KEY" > secrets/local_key
unset KEY
read -r -s -p 'MQTT password: ' PW; printf '\n'
printf '%s' "$PW" > secrets/mqtt_password
unset PW
chmod 600 .env secrets/local_key secrets/mqtt_password
```

The local key must be exactly 16 bytes. The secret files must be owned by
the UID/GID configured in `.env`. Docker Compose mounts them read-only at
`/run/secrets/`. The container does not require privileged mode or exposed
ports.

Build, check secret access without contacting the camera, and start:

```bash
docker compose build
docker compose run --rm --no-deps --entrypoint python emos2mqtt -c \
'from pathlib import Path; assert len(Path("/run/secrets/local_key").read_bytes()) == 16; assert Path("/run/secrets/mqtt_password").read_bytes(); print("Secrets: OK")'
docker compose up -d
docker compose logs -f --tail=50
```

Use `sudo` for Docker commands if required by your installation. Exit the log
viewer with Ctrl+C; the container keeps running. Look for `MQTT connected`
and `Camera TCP connected`, then check Home Assistant's MQTT devices.

Test normal controls and verify camera reports before blocking internet access.
Keep a working recovery path. Do not reset or re-pair the camera just to test
the bridge; doing so may change its local key.

To stop the bridge:

```bash
docker compose down
```

## Design and limitations

- Passive state reports, with no optimistic state confirmation. States can
  be unknown at startup or after reconnect until the camera reports them.
- Application-level heartbeat every 20 seconds and automatic TCP reconnect.
- Fixed MQTT client ID, topics and discovery identifiers. Do not run multiple
  copies against the same broker without adapting and reviewing the code/ACLs.
- Default device/entity labels in this release are German. MQTT topics are
  language-independent.
- MQTT uses plain TCP in this version. Use an isolated, trusted LAN, restricted
  broker ACLs and authentication. Do not expose MQTT or the camera to the
  internet. TLS is not implemented by this bridge.
- Retained incoming commands are ignored; new authorized commands can control
  the camera. Treat MQTT credentials as control credentials.
- No dependency on a Tuya cloud connection during the tested local operation;
  initial pairing and retrieval of credentials are separate matters.
- The generic Compose example and source are provided as-is. No official
  support or maintenance commitment is implied.

## Privacy and contributions

Never upload `.env`, `secrets/`, device exports, raw logs, diagnostic dumps,
network captures or unredacted screenshots. For bug reports, provide model,
firmware/protocol version, sanitized error descriptions and only relevant
anonymized datapoint information. Product IDs identify product variants;
individual device IDs and local keys must stay private.

Dependencies: [TinyTuya](https://github.com/jasonacox/tinytuya) and
[Paho MQTT](https://github.com/eclipse-paho/paho.mqtt.python).
Project license: MIT (dependencies retain their own licenses).
