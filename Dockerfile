FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN pip install --no-cache-dir tinytuya==1.21.2 paho-mqtt==2.1.0
COPY bridge.py /app/bridge.py
USER 1000:1000
CMD ["python", "/app/bridge.py"]
