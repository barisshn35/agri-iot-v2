# syntax=docker/dockerfile:1
FROM python:3.12.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    METRICS_PORT=9112
RUN useradd --system --uid 10001 --user-group --home-dir /app --shell /usr/sbin/nologin app
COPY common/requirements.txt /build/common/requirements.txt
COPY nodewatch/requirements.txt /build/nodewatch/requirements.txt
RUN pip install -r /build/nodewatch/requirements.txt
WORKDIR /app
COPY common/agri_common agri_common/
COPY nodewatch/nodewatch nodewatch/
USER 10001:10001
EXPOSE 9112
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('METRICS_PORT', '9112') + '/metrics', timeout=3)"]
CMD ["python", "-m", "nodewatch"]
