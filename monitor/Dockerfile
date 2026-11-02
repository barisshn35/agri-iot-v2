# syntax=docker/dockerfile:1
FROM node:24.13.1-alpine AS ui
WORKDIR /build/frontend
COPY monitor/frontend/package.json monitor/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY monitor/locales/ /build/locales/
COPY monitor/frontend/ ./
RUN npm run build

FROM python:3.12.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/venv
COPY services/common/requirements.txt /build/services/common/requirements.txt
COPY monitor/requirements.txt /build/monitor/requirements.txt
RUN /opt/venv/bin/pip install -r /build/monitor/requirements.txt

FROM python:3.12.12-slim AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    DB_PATH=/data/monitor.db
RUN useradd --system --uid 10001 --user-group --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /data && chown app:app /data
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY services/common/agri_common agri_common/
COPY monitor/app/ app/
COPY monitor/locales/ locales/
COPY monitor/adduser.py .
COPY --from=ui /build/app/static app/static
USER 10001:10001
VOLUME ["/data"]
EXPOSE 8080 8081
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"]
CMD ["uvicorn", "--factory", "app.main:app_factory", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "172.28.0.10", "--no-server-header"]
