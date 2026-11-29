from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from agri_common.schema import ID_PATTERN
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import field
from . import comparison as comparison_output
from .analytics import AGGS, DEFAULT_RANGE, DEFAULT_REFRESH, RANGES, REFRESH, compute_window
from .campaign import FILTERS, MAX_PAGE_SIZE, PAGE_SIZE, CampaignError, CampaignStore, filter_runs, page, runs_csv
from .auth import COOKIE_NAME, LoginLimiter, SessionSigner, check_credentials, password_fingerprint
from .config import BROKERS, CLOSE_ABOVE, OPEN_BELOW, Settings, load_settings
from .db import Database
from .exports import CSV_HEADERS, EXPORTS, stream_csv
from .ingest import IngestStats, Ingestor
from .internal import InternalServer
from .mqtt_client import BrokerGate
from .prom import SERIES_METRICS, PromClient, PromError
from .runstate import RunState
from . import status as status_model
from . import resources as resources_model

TOPOLOGY_FILE = Path(__file__).resolve().parent / "topology.json"
ANOMALY_WINDOW_S = 600
HISTORY_WINDOW_S = 86400
HISTORY_STEP_S = 60
HISTORY_TTL_S = 60
HISTORY_RANGE = "24h"
HISTORY_POINTS = 400
LONG_TTL_S = 300
RESOURCE_HISTORY_RANGE = "15m"
RESOURCE_HISTORY_POINTS = 90
EMPTY_RATES: dict[str, Any] = {"field-net": None, "wan-a": None, "wan-b": None, "brokers": {}}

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
    prom = PromClient(settings.prometheus_url, settings.scrape_interval_s, transport=prom_transport, lt_url=settings.prometheus_lt_url or None)
    run_state = RunState(settings.state_dir, settings.state_stale_s)
    gate = BrokerGate(settings, ingestor, run_state, clock=clock)
    campaign_store = CampaignStore(settings.run_data_dir)
    topology = json.loads(TOPOLOGY_FILE.read_text(encoding="utf-8"))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = []
        internal = None
        if settings.start_background:
            await asyncio.to_thread(_poll_state)
            if settings.internal_port:
                internal = InternalServer(settings.internal_bind, settings.internal_port, gate.state)
                internal.start()
            tasks = [asyncio.create_task(_retention_loop()), asyncio.create_task(_state_loop())]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            if internal:
                internal.stop()
            await asyncio.to_thread(gate.close)
            prom.close()

    def _poll_state() -> None:
        try:
            gate.poll()
        except Exception:
            log.exception("reading the experiment state failed, closing broker connections")
            gate.close()

    async def _state_loop():
        while True:
            await asyncio.sleep(settings.state_poll_s)
            await asyncio.to_thread(_poll_state)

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
    app.state.gate = gate
    app.state.run_state = run_state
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
            "state_poll_s": settings.state_poll_s,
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

    def parse_agg(agg: str) -> str:
        if agg not in AGGS:
            raise ApiError(400, "invalid_agg")
        return agg

    def prom_first(w) -> float | None:
        return prom.first_sample(w.source, clock())

    @app.get("/api/vm/series")
    def vm_series(metric: str = "cpu", range: str = DEFAULT_RANGE, points: int = Query(800, ge=1, le=10000), agg: str = "avg"):
        if metric not in SERIES_METRICS:
            raise ApiError(400, "invalid_metric")
        w = window_for(range, points)
        agg = parse_agg(agg)
        return {"metric": metric, **_win(w, prom_first(w)), "agg": agg, "series": prom.range_series(metric, w, agg)}

    @app.get("/api/targets")
    def targets():
        return {"jobs": prom.job_health(clock()), "ts": clock()}

    def _win(w, first_ts: float | None = None) -> dict[str, Any]:
        return {"start": w.start, "end": w.end, "step": w.step, "rate_window": w.rate_window, "source": w.source,
                "first_ts": first_ts, "no_data_before": first_ts if first_ts is not None and first_ts > w.start else None}

    @app.get("/api/containers")
    def containers():
        return {"containers": prom.containers(clock()), "ts": clock()}

    @app.get("/api/brokers")
    def brokers():
        return {"brokers": prom.brokers(clock()), "ts": clock()}

    @app.get("/api/alerts")
    def alerts():
        try:
            return {"available": True, "alerts": prom.alerts(), "ts": clock()}
        except PromError as exc:
            return {"available": False, "error": str(exc), "alerts": [], "ts": clock()}

    @app.get("/api/overview")
    def overview():
        now = clock()
        current = run_state.current(now)
        try:
            nodes, prom_error = prom.nodes(now), None
        except PromError as exc:
            nodes, prom_error = [], str(exc)
        status = {n["node"]: n for n in field.node_status(db, now, settings.stale_after_s)}
        router = status.get("router")
        wan_state = current["wan_state"] if current["active"] else (router["wan_state"] if router else None)
        hub = status.get("hub") or status.get("fieldfog")
        return {
            "nodes": nodes,
            "prom_error": prom_error,
            "hub_status": {"wan_state": hub["wan_state"], "stale": hub["stale"], "ts": hub["ts"]} if hub else None,
            "wan_state": wan_state,
            "placement": current["placement"],
            "profile": current["profile"],
            "phase": current["phase"],
            "stale": current["stale"],
            "broker_gate": gate_state(),
            "ts": now,
        }

    def gate_state() -> dict[str, Any]:
        return {**gate.state(), "allowed": gate.allowed}

    status_cache: dict[str, Any] = {"at": None, "body": None, "history_checked": False}
    status_lock = threading.Lock()

    def _hub_seen(now: float) -> bool:
        if db.hub_seen() is not None:
            return True
        if not status_cache["history_checked"]:
            hub = (topology.get("hub") or {}).get("name")
            if hub and (topology.get("hub") or {}).get("vpn_ip") and prom.ever_up(hub, now):
                db.mark_hub_seen(now)
            status_cache["history_checked"] = True
        return db.hub_seen() is not None

    def _status_body(now: float) -> dict[str, Any]:
        current = run_state.current(now)
        run = {key: current.get(key) for key in ("run_id", "family", "profile", "wan_state", "stale", "problem",
                                                  "phase_remaining_s", "done", "total", "phase_started_at",
                                                  "phase_ends_at", "condition")}
        try:
            targets = prom.targets_up(now)
            seen = _hub_seen(now)
            try:
                rules, rule_error = prom.alerts(), None
            except PromError as exc:
                rules, rule_error = [], str(exc)
        except PromError as exc:
            view = status_model.build(topology, [], current, hub_seen=False, rule_alerts=[])
            return {**view, "vms": [], "alerts": [], "groups": [], "counts": {"unexpected": 0, "standby": 0},
                    "available": False, "error": str(exc), "rules_available": False, "run": run,
                    "rates": EMPTY_RATES, "topology": topology, "ts": now}
        try:
            rates = prom.link_rates(now)
        except PromError:
            rates = EMPTY_RATES
        try:
            router_profile = prom.router_profile(now)
        except PromError:
            router_profile = None
        view = status_model.build(topology, targets, current, hub_seen=seen, rule_alerts=rules,
                                  router_profile=router_profile)
        if view["hub"]["seen_now"] and db.hub_seen() is None:
            db.mark_hub_seen(now)
        return {**view, "available": True, "rules_available": rule_error is None, "run": run,
                "rates": rates, "router_profile": router_profile, "topology": topology, "ts": now}

    resource_cache: dict[str, Any] = {"at": None, "body": None}
    resource_lock = threading.Lock()

    def _resources_body(now: float) -> dict[str, Any]:
        view = cached_status(now)
        health = {vm["vm"]: vm["health"] for vm in view.get("vms", [])}
        try:
            values = prom.resource_values(now)
            try:
                containers = prom.containers(now)
            except PromError:
                containers = []
            w = window_for(RESOURCE_HISTORY_RANGE, RESOURCE_HISTORY_POINTS)
            history = prom.resource_history(w)
        except PromError as exc:
            return {"available": False, "error": str(exc), "servers": [], "ts": now}
        servers = resources_model.build(topology, health, values, containers, history, now)
        return {"available": True, "servers": servers, "history": {**_win(w)}, "ts": now}

    @app.get("/api/resources")
    def resources():
        now = clock()
        with resource_lock:
            if not _fresh(resource_cache["at"], now):
                resource_cache["body"] = _resources_body(now)
                resource_cache["at"] = now
            return resource_cache["body"]

    @app.get("/api/network")
    def network(range: str = DEFAULT_RANGE, points: int = Query(600, ge=1, le=10000), agg: str = "avg"):
        agg = parse_agg(agg)
        now = clock()
        current = run_state.current(now)
        expected = current.get("profile") if current.get("active") else None
        body: dict[str, Any] = {"available": True, "wan_state": current.get("wan_state"), "ts": now}
        try:
            actual = prom.router_profile(now)
            body["wan"] = prom.wan_directions(now)
            w = window_for(range, points)
            body["series"] = {**_win(w, prom_first(w)), "agg": agg, "series": prom.wan_series(w, agg)}
        except PromError as exc:
            actual = None
            body.update(available=False, error=str(exc), wan={i: {"tx": None, "rx": None} for i in ("wan-a", "wan-b")},
                        series=None)
        body["profile"] = {"expected": expected, "actual": actual,
                           "match": None if not expected or not actual else expected == actual}
        body["profile_check"] = latest_profile_check()
        return body

    def latest_profile_check() -> dict[str, Any] | None:
        names = campaign_store.matrices()
        if not names:
            return None
        try:
            runs = campaign_store.runs(names[-1])
        except CampaignError:
            return None
        checked = [r for r in runs if r.get("profile_check") not in (None, "")]
        if not checked:
            return None
        last = checked[-1]
        return {"run_id": last.get("run_id"), "profile": last.get("profile"), "status": last.get("profile_check")}

    history_cache: dict[str, dict[str, Any]] = {}
    history_lock = threading.Lock()

    @app.get("/api/alerts/history")
    def alerts_history(range: str = HISTORY_RANGE):
        now = clock()
        if range not in RANGES:
            raise ApiError(400, "invalid_range")
        w = compute_window(RANGES[range], HISTORY_POINTS, settings.scrape_interval_s, now)
        step = HISTORY_STEP_S if RANGES[range] <= HISTORY_WINDOW_S else w.step
        ttl = HISTORY_TTL_S if RANGES[range] <= HISTORY_WINDOW_S else LONG_TTL_S
        with history_lock:
            entry = history_cache.setdefault(range, {"at": None, "body": None})
            at = entry["at"]
            if at is None or not 0 <= now - at < ttl:
                try:
                    items = prom.alert_history(now, RANGES[range], step, w)
                    for item in items:
                        item["folded"] = item["name"] in status_model.REPLACED_RULES
                    entry["body"] = {"available": True, "items": items}
                except PromError as exc:
                    entry["body"] = {"available": False, "error": str(exc), "items": []}
                entry["at"] = now
            body = entry["body"]
        first = prom_first(w)
        return {**body, "window_s": RANGES[range], "source": w.source, "first_ts": first,
                "no_data_before": first if first is not None and first > now - RANGES[range] else None, "ts": now}

    def _fresh(at: float | None, now: float) -> bool:
        return at is not None and 0 <= now - at < settings.scrape_interval_s

    def cached_status(now: float) -> dict[str, Any]:
        with status_lock:
            if not _fresh(status_cache["at"], now):
                status_cache["body"] = _status_body(now)
                status_cache["at"] = now
            return status_cache["body"]

    @app.get("/api/status")
    def status():
        return {**cached_status(clock()), "broker_gate": gate_state()}

    field_cache: dict[str, Any] = {"at": None, "nodewatch": None}
    field_lock = threading.Lock()

    def field_live(now: float) -> dict[str, Any]:
        view = cached_status(now)
        hub_name = (topology.get("hub") or {}).get("name") or "hub"
        hub_row = next((vm for vm in view.get("vms", []) if vm["vm"] == hub_name), None)
        jobs = {s["job"]: s["state"] for s in hub_row["services"]} if hub_row else {}
        with field_lock:
            if not _fresh(field_cache["at"], now):
                try:
                    field_cache["nodewatch"] = prom.nodewatch(now)
                except PromError:
                    field_cache["nodewatch"] = None
                field_cache["at"] = now
            nodewatch = field_cache["nodewatch"]
        available = view.get("available", False) and nodewatch is not None
        state = (view.get("hub") or {}).get("state") if view.get("available") else None
        if state == "up":
            hub = {"state": state, "tunnel": True, "broker": jobs.get("mosquitto-exporter") == "running",
                   "nodewatch": jobs.get("nodewatch") == "running"}
        elif state == "unreachable":
            hub = {"state": state, "tunnel": False, "broker": False, "nodewatch": False}
        else:
            hub = {"state": state, "tunnel": None, "broker": None, "nodewatch": None}
        return {"available": available, "nodewatch": nodewatch or {}, "hub": hub}

    @app.get("/api/run/current")
    def run_current():
        now = clock()
        return {**run_state.current(now), "progress": run_state.progress(now), "broker_gate": gate_state(), "ts": now}

    anomaly_cache: dict[str, Any] = {"at": None, "value": None}
    anomaly_lock = threading.Lock()

    def anomaly_coverage(now: float) -> dict[str, Any]:
        with anomaly_lock:
            if not _fresh(anomaly_cache["at"], now):
                try:
                    anomaly_cache["value"] = prom.anomalies(now, ANOMALY_WINDOW_S)
                except PromError:
                    anomaly_cache["value"] = None
                anomaly_cache["at"] = now
            value = anomaly_cache["value"]
        if value is None:
            return {"available": False, "window_s": ANOMALY_WINDOW_S, "detected": None, "injected": None, "coverage": None}
        injected = value["injected"]
        coverage = round(min(1.0, value["detected"] / injected), 4) if injected > 0 else None
        return {"available": True, "window_s": ANOMALY_WINDOW_S, **value, "coverage": coverage}

    @app.get("/api/run/live")
    def run_live():
        now = clock()
        matrices = campaign_store.matrices()
        return {**run_state.live(), "anomalies": anomaly_coverage(now), "matrix": matrices[-1] if matrices else None,
                "indicative": True, "ts": now}

    def campaign_rows(matrix: str | None) -> tuple[str | None, list[str], list[dict[str, Any]]]:
        names = campaign_store.matrices()
        chosen = matrix or (names[-1] if names else None)
        if chosen is None:
            return None, names, []
        try:
            return chosen, names, campaign_store.runs(chosen)
        except CampaignError as exc:
            raise ApiError(400, exc.code) from None

    def filtered(rows, status, family, arch, profile, since, now):
        try:
            return filter_runs(rows, {"status": status, "family": family, "arch": arch, "profile": profile}, since, now)
        except CampaignError as exc:
            raise ApiError(400, exc.code) from None

    @app.get("/api/campaign")
    def campaign(matrix: str | None = None, status: str | None = None, family: str | None = None,
                 arch: str | None = None, profile: str | None = None, since: str | None = None,
                 page_number: int = Query(1, alias="page", ge=1), page_size: int = Query(PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)):
        chosen, names, rows = campaign_rows(matrix)
        now = clock()
        current = run_state.current(now)
        eta_s = current["eta_s"] if current["active"] else None
        rows_sorted = sorted(rows, key=lambda row: (row["finished_at"] is None, -(row["finished_at"] or 0), row["run_id"]))
        return {
            "matrix": chosen,
            "matrices": names,
            "progress": campaign_store.progress(chosen, rows) if chosen else [],
            **page(filtered(rows_sorted, status, family, arch, profile, since, now), page_number, page_size),
            "options": {key: sorted({str(r[key]) for r in rows if r[key] is not None}) for key in FILTERS},
            "total_runs": len(rows),
            "done": current["done"],
            "total": current["total"],
            "eta_s": eta_s,
            "ends_at": now + eta_s if eta_s is not None else None,
            "ts": now,
        }

    @app.get("/api/campaign/runs.csv")
    def campaign_csv(matrix: str | None = None, status: str | None = None, family: str | None = None,
                     arch: str | None = None, profile: str | None = None, since: str | None = None, lang: str | None = None):
        chosen, _, rows = campaign_rows(matrix)
        rows = filtered(rows, status, family, arch, profile, since, clock())
        body = runs_csv(rows, CSV_HEADERS)
        return Response(body, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{chosen or "campaign"}-runs.csv"'})

    @app.get("/api/campaign/run")
    def campaign_run(matrix: str, run_id: str):
        try:
            return {**campaign_store.run_detail(matrix, run_id), "ts": clock()}
        except CampaignError as exc:
            raise ApiError(404, exc.code) from None

    @app.get("/api/run/recent")
    def run_recent():
        return {"runs": campaign_store.recent(), "ts": clock()}

    @app.get("/api/comparison/outputs")
    def comparison_outputs():
        return {"outputs": comparison_output.list_outputs(settings.analysis_dir), "rqs": list(comparison_output.RQS)}

    @app.get("/api/comparison")
    def comparison(output: str, rq: str):
        try:
            return comparison_output.load_comparison(settings.analysis_dir, output, rq)
        except comparison_output.ComparisonError as exc:
            raise ApiError(404, exc.code) from None

    @app.get("/api/comparison/csv")
    def comparison_csv(output: str, rq: str, name: str):
        try:
            path = comparison_output.source_csv_path(settings.analysis_dir, output, rq, name)
        except comparison_output.ComparisonError as exc:
            raise ApiError(404, exc.code) from None
        return FileResponse(path, media_type="text/csv; charset=utf-8", filename=name)

    @app.get("/api/field/nodes")
    def field_nodes():
        now = clock()
        return {**field.field_nodes(db, now, settings.stale_after_s), "live": field_live(now), "ts": now}

    @app.get("/api/field/node-events")
    def field_node_events(range: str = DEFAULT_RANGE):
        w = window_for(range, 800)
        return {"events": field.node_events(db, w), **_win(w), "limit": field.MAX_EVENTS}

    @app.get("/api/field/sensors")
    def field_sensors(metric: str = SOIL_METRIC, range: str = DEFAULT_RANGE, points: int = Query(800, ge=1, le=10000),
                      arch: str | None = None, device: list[str] | None = Query(None), agg: str = "avg"):
        if metric not in field.SENSOR_METRICS:
            raise ApiError(400, "invalid_metric")
        w = window_for(range, points)
        data = field.sensor_series(db, metric, w, parse_arch(arch), parse_devices(device), parse_agg(agg))
        rule = {"open_below": OPEN_BELOW, "close_above": CLOSE_ABOVE} if metric == SOIL_METRIC else None
        return {"metric": metric, **_win(w, field.first_record(db, "sensor_readings")), "source": "db", "rule": rule, **data}

    @app.get("/api/field/events")
    def field_events(range: str = DEFAULT_RANGE, arch: str | None = None, device: list[str] | None = Query(None)):
        w = window_for(range, 800)
        data = field.irrigation_events(db, w, parse_arch(arch), parse_devices(device))
        return {**data, **_win(w), "limit": field.MAX_EVENTS}

    @app.get("/api/field/power")
    def field_power(metric: str = "power", range: str = DEFAULT_RANGE, points: int = Query(800, ge=1, le=10000),
                    arch: str | None = None, device: list[str] | None = Query(None), agg: str = "avg"):
        if metric not in field.POWER_METRICS:
            raise ApiError(400, "invalid_metric")
        w = window_for(range, points)
        data = field.power_series(db, metric, w, parse_arch(arch), parse_devices(device), settings.energy_max_gap_s, parse_agg(agg))
        return {"metric": metric, **_win(w, field.first_record(db, "power_readings")), "source": "db", **data}

    @app.get("/api/ingest/status")
    def ingest_status():
        return {**stats.snapshot(), "tables": field.table_counts(db), "ts": clock(),
                "configured": {name: settings.broker(name) is not None for name in BROKERS},
                "gate": gate_state()}

    def _csv(kind: str, range_key: str, arch: str | None, devices: list[str] | None, lang: str | None,
             filename: str):
        if range_key not in RANGES:
            raise ApiError(400, "invalid_range")
        now = clock()
        gen = stream_csv(db, kind, now - RANGES[range_key], now, parse_arch(arch), parse_devices(devices))
        return StreamingResponse(gen, media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.get("/api/export/{name}.csv")
    def export_named(name: str, range: str = DEFAULT_RANGE, arch: str | None = None,
                     device: list[str] | None = Query(None), lang: str | None = None):
        if name not in EXPORTS:
            raise ApiError(404, "not_found")
        return _csv(name, range, arch, device, lang, f"{name}.csv")

    return app


def app_factory() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("paho").setLevel(logging.WARNING)
    return create_app()
