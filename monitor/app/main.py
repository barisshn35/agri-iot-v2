from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from typing import Any, Callable

import httpx
from agri_common.schema import ID_PATTERN
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import field
from .analytics import DEFAULT_RANGE, DEFAULT_REFRESH, RANGES, REFRESH, compute_window
from .auth import COOKIE_NAME, LoginLimiter, SessionSigner, check_credentials, password_fingerprint
from .config import BROKERS, CLOSE_ABOVE, OPEN_BELOW, Settings, load_settings
from .db import Database
from .exports import EXPORTS, load_csv_headers, stream_csv
from .ingest import IngestStats, Ingestor
from .mqtt_client import build_subscriptions
from .prom import SERIES_METRICS, PromClient, PromError

log = logging.getLogger("agri.monitor")

ARCHES = ("edge", "fog", "cloud")
MAX_DEVICE_FILTER = 20
SOIL_METRIC = "soil"

PUBLIC_PATHS = {("GET", "/login"), ("POST", "/login"), ("POST", "/logout"), ("GET", "/healthz"),
                ("GET", "/favicon.svg")}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, **extra: Any):
        self.status, self.code, self.extra = status, code, extra


def _err(status: int, code: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": code, **extra}, status_code=status)


def create_app(settings: Settings | None = None, *, prom_transport: httpx.BaseTransport | None = None,
               clock: Callable[[], float] = time.time) -> FastAPI:
    settings = settings or load_settings()
    db = Database(settings.db_path)
    stats = IngestStats()
    ingestor = Ingestor(db, stats, settings.future_ts_tolerance_s, clock=clock)
    signer = SessionSigner(settings.session_secret, settings.session_hours * 3600)
    limiter = LoginLimiter(settings.lockout_attempts, settings.lockout_seconds, clock=clock)
    prom = PromClient(settings.prometheus_url, settings.scrape_interval_s, transport=prom_transport)
    csv_headers = load_csv_headers(settings.locales_dir)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        subscriptions = []
        retention_task = None
        if settings.start_background:
            subscriptions = build_subscriptions(settings, ingestor, clock=clock)
            for subscription in subscriptions:
                subscription.start()
            retention_task = asyncio.create_task(_retention_loop())
        try:
            yield
        finally:
            if retention_task:
                retention_task.cancel()
            for subscription in subscriptions:
                subscription.stop()
            prom.close()

    async def _retention_loop():
        while True:
            try:
                await asyncio.to_thread(run_retention)
            except Exception:
                log.exception("retention cleanup failed")
            await asyncio.sleep(86400)

    def run_retention(now: float | None = None) -> dict[str, int]:
        cutoff = (clock() if now is None else now) - settings.retention_days * 86400
        removed = db.purge_older_than(cutoff)
        log.info("retention: removed %s", removed)
        return removed

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.stats = stats
    app.state.ingestor = ingestor
    app.state.limiter = limiter
    app.state.run_retention = run_retention

    def current_user(request: Request) -> str | None:
        data = signer.verify(request.cookies.get(COOKIE_NAME), clock())
        if not data:
            return None
        stored = db.get_user_hash(data["u"])
        if not stored or password_fingerprint(settings.session_secret, stored) != data["f"]:
            return None
        return data["u"]

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def window_for(range_key: str, points: int):
        if range_key not in RANGES:
            raise ApiError(400, "invalid_range")
        return compute_window(RANGES[range_key], points, settings.scrape_interval_s, clock())

    def parse_arch(arch: str | None) -> str | None:
        if arch in (None, "", "all"):
            return None
        if arch not in ARCHES:
            raise ApiError(400, "invalid_arch")
        return arch

    def parse_devices(devices: list[str] | None) -> list[str]:
        devices = [d for d in (devices or []) if d]
        if len(devices) > MAX_DEVICE_FILTER or any(not ID_PATTERN.fullmatch(d) for d in devices):
            raise ApiError(400, "invalid_device")
        return sorted(set(devices))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        method = request.method
        public = (method, path) in PUBLIC_PATHS or (method == "HEAD" and ("GET", path) in PUBLIC_PATHS) \
            or (method in ("GET", "HEAD") and path.startswith("/assets/"))
        if not public:
            user = await asyncio.to_thread(current_user, request)
            if user is None:
                if path.startswith("/api/"):
                    response: Response = _err(401, "unauthorized")
                else:
                    response = RedirectResponse("/login", status_code=302)
                _secure(response, path)
                return response
            request.state.user = user
        response = await call_next(request)
        _secure(response, path)
        return response

    def _secure(response: Response, path: str) -> None:
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if not path.startswith("/assets/"):
            response.headers["Cache-Control"] = "no-store"

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError):
        return _err(exc.status, exc.code, **exc.extra)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        return _err(400, "invalid_request")

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        codes = {404: "not_found", 405: "method_not_allowed", 401: "unauthorized", 413: "payload_too_large"}
        return _err(exc.status_code, codes.get(exc.status_code, "http_error"))

    @app.exception_handler(PromError)
    async def _prom(request: Request, exc: PromError):
        return _err(502, str(exc))

    def _index() -> Response:
        index = settings.static_dir / "index.html"
        if not index.is_file():
            return _err(503, "frontend_not_built")
        return FileResponse(index, media_type="text/html")

    @app.get("/")
    def root():
        return _index()

    @app.get("/login")
    def login_page(request: Request):
        if current_user(request):
            return RedirectResponse("/", status_code=302)
        return _index()

    @app.get("/favicon.svg")
    def favicon():
        icon = settings.static_dir / "favicon.svg"
        if not icon.is_file():
            return _err(404, "not_found")
        return FileResponse(icon, media_type="image/svg+xml")

    @app.get("/assets/{name}")
    def asset(name: str):
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name) or name.startswith("."):
            return _err(404, "not_found")
        path = settings.static_dir / "assets" / name
        if not path.is_file():
            return _err(404, "not_found")
        resp = FileResponse(path)
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.post("/login")
    async def login(request: Request):
        ip = client_ip(request)
        wait = limiter.retry_after(ip)
        if wait:
            return _err(429, "locked", retry_after=wait)
        if "application/json" not in request.headers.get("content-type", ""):
            return _err(415, "unsupported_media_type")
        raw = await request.body()
        if len(raw) > 8192:
            return _err(413, "payload_too_large")
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            return _err(400, "invalid_json")
        username = body.get("username") if isinstance(body, dict) else None
        password = body.get("password") if isinstance(body, dict) else None
        if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
            return _err(400, "missing_credentials")
        username, password = username[:64], password[:1024]
        ok = await asyncio.to_thread(check_credentials, db.get_user_hash, username, password)
        if not ok:
            locked_for = limiter.fail(ip)
            if locked_for:
                return _err(429, "locked", retry_after=locked_for)
            return _err(401, "invalid_credentials")
        limiter.success(ip)
        stored = db.get_user_hash(username) or ""
        token = signer.sign(username, password_fingerprint(settings.session_secret, stored), clock())
        resp = JSONResponse({"ok": True, "username": username})
        resp.set_cookie(COOKIE_NAME, token, max_age=settings.session_hours * 3600, httponly=True,
                        secure=settings.cookie_secure, samesite="strict", path="/")
        return resp

    @app.post("/logout")
    def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=settings.cookie_secure, samesite="strict")
        return resp

    @app.get("/api/me")
    def me(request: Request):
        return {"username": request.state.user}

    @app.get("/api/config")
    def config():
        return {
            "scrape_interval": settings.scrape_interval_s,
            "open_below": OPEN_BELOW,
            "close_above": CLOSE_ABOVE,
            "stale_after": settings.stale_after_s,
            "retention_days": settings.retention_days,
            "ranges": list(RANGES),
            "refresh": list(REFRESH),
            "default_range": DEFAULT_RANGE,
            "default_refresh": DEFAULT_REFRESH,
            "brokers": {name: settings.broker(name) is not None for name in BROKERS},
            "server_time": clock(),
        }

    @app.get("/api/vms")
    def vms():
        return {"vms": prom.vm_status(clock()), "ts": clock()}

    @app.get("/api/vm/series")
    def vm_series(metric: str = "cpu", range: str = DEFAULT_RANGE, points: int = Query(800, ge=1, le=10000)):
        if metric not in SERIES_METRICS:
            raise ApiError(400, "invalid_metric")
        w = window_for(range, points)
        return {"metric": metric, **_win(w), "series": prom.range_series(metric, w)}

    @app.get("/api/targets")
    def targets():
        return {"jobs": prom.job_health(clock()), "ts": clock()}

    def _win(w) -> dict[str, int]:
        return {"start": w.start, "end": w.end, "step": w.step, "rate_window": w.rate_window}

    @app.get("/api/latency")
    def latency(range: str = DEFAULT_RANGE, arch: str | None = None):
        if range not in RANGES:
            raise ApiError(400, "invalid_range")
        now = clock()
        return {"rows": field.latency_table(db, now - RANGES[range], now, parse_arch(arch)),
                "start": now - RANGES[range], "end": now}

    @app.get("/api/field/devices")
    def field_devices(arch: str | None = None, device: list[str] | None = Query(None)):
        now = clock()
        return {
            **field.device_status(db, now, settings.stale_after_s, parse_arch(arch), parse_devices(device)),
            "nodes": field.node_status(db, now, settings.stale_after_s),
            "known": field.known_devices(db),
            "stale_after": settings.stale_after_s,
            "ts": now,
        }

    @app.get("/api/field/sensors")
    def field_sensors(metric: str = SOIL_METRIC, range: str = DEFAULT_RANGE, points: int = Query(800, ge=1, le=10000),
                      arch: str | None = None, device: list[str] | None = Query(None)):
        if metric not in field.SENSOR_METRICS:
            raise ApiError(400, "invalid_metric")
        w = window_for(range, points)
        data = field.sensor_series(db, metric, w, parse_arch(arch), parse_devices(device))
        rule = {"open_below": OPEN_BELOW, "close_above": CLOSE_ABOVE} if metric == SOIL_METRIC else None
        return {"metric": metric, **_win(w), "rule": rule, **data}

    @app.get("/api/field/events")
    def field_events(range: str = DEFAULT_RANGE, arch: str | None = None, device: list[str] | None = Query(None)):
        w = window_for(range, 800)
        data = field.irrigation_events(db, w, parse_arch(arch), parse_devices(device))
        return {**data, **_win(w), "limit": field.MAX_EVENTS}

    @app.get("/api/field/power")
    def field_power(metric: str = "power", range: str = DEFAULT_RANGE, points: int = Query(800, ge=1, le=10000),
                    arch: str | None = None, device: list[str] | None = Query(None)):
        if metric not in field.POWER_METRICS:
            raise ApiError(400, "invalid_metric")
        w = window_for(range, points)
        data = field.power_series(db, metric, w, parse_arch(arch), parse_devices(device), settings.energy_max_gap_s)
        return {"metric": metric, **_win(w), **data}

    @app.get("/api/field/resilience")
    def field_resilience(range: str = DEFAULT_RANGE, points: int = Query(800, ge=1, le=10000),
                         arch: str | None = None, device: list[str] | None = Query(None)):
        w = window_for(range, points)
        return {**_win(w), **field.resilience(db, w, parse_arch(arch), parse_devices(device))}

    @app.get("/api/ingest/status")
    def ingest_status():
        return {**stats.snapshot(), "tables": field.table_counts(db), "ts": clock(),
                "configured": {name: settings.broker(name) is not None for name in BROKERS}}

    def _csv(kind: str, range_key: str, arch: str | None, devices: list[str] | None, lang: str | None,
             filename: str):
        if range_key not in RANGES:
            raise ApiError(400, "invalid_range")
        if lang not in (None, "") and lang not in csv_headers:
            raise ApiError(400, "invalid_lang")
        now = clock()
        gen = stream_csv(db, kind, now - RANGES[range_key], now, parse_arch(arch), parse_devices(devices),
                         csv_headers.get(lang) if lang else None)
        return StreamingResponse(gen, media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.get("/api/export.csv")
    def export_messages(range: str = "7d", arch: str | None = None, lang: str | None = None):
        return _csv("messages", range, arch, None, lang, "latency.csv")

    @app.get("/api/export/{name}.csv")
    def export_named(name: str, range: str = DEFAULT_RANGE, arch: str | None = None,
                     device: list[str] | None = Query(None), lang: str | None = None):
        if name not in EXPORTS or name == "messages":
            raise ApiError(404, "not_found")
        return _csv(name, range, arch, device, lang, f"{name}.csv")

    return app


def app_factory() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("paho").setLevel(logging.WARNING)
    return create_app()
