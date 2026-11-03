# syntax=docker/dockerfile:1
FROM python:3.12.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    METRICS_PORT=9109 \
    LABELS_PATH=/data/labels.csv \
    DATASET_PATH=/data/scan.csv \
    REPLAY_PATH=/data/esp32.csv
RUN useradd --system --uid 10001 --user-group --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /data && chown app:app /data
COPY common/requirements.txt /build/common/requirements.txt
COPY vsensors/requirements.txt /build/vsensors/requirements.txt
RUN pip install -r /build/vsensors/requirements.txt
WORKDIR /app
COPY common/agri_common agri_common/
COPY vsensors/vsensors vsensors/
USER 10001:10001
VOLUME ["/data"]
EXPOSE 9109
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('METRICS_PORT', '9109') + '/metrics', timeout=3)"]
CMD ["python", "-m", "vsensors"]
