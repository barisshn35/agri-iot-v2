# syntax=docker/dockerfile:1
FROM python:3.12.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/venv
COPY common/requirements.txt /build/common/requirements.txt
COPY decision/requirements.txt /build/decision/requirements.txt
RUN /opt/venv/bin/pip install -r /build/decision/requirements.txt

FROM python:3.12.12-slim AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    METRICS_PORT=9108 \
    SF_DB_PATH=/data/sf-decision.db \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1
RUN useradd --system --uid 10001 --user-group --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /data && chown app:app /data
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY common/agri_common agri_common/
COPY sfqueue/sfqueue sfqueue/
COPY decision/decision decision/
USER 10001:10001
VOLUME ["/data"]
EXPOSE 9108
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('METRICS_PORT', '9108') + '/metrics', timeout=3)"]
CMD ["python", "-m", "decision"]
