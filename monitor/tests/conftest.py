import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.config import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parent.parent
NOW = 1_760_000_000.0
PASSWORD = "correct horse battery"


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


def prom_handler(request: httpx.Request) -> httpx.Response:
    q = request.url.params.get("query", "")
    labels = lambda vm: {"vm": vm, "instance": f"{vm}:9100"}  # noqa: E731
    if request.url.path == "/api/v1/alerts":
        alerts = [
            {"labels": {"alertname": "DiskAbove85", "severity": "warning", "vm": "fog"}, "state": "pending", "activeAt": "2026-01-01T00:00:00Z"},
            {"labels": {"alertname": "TargetDown", "severity": "warning", "vm": "fog"}, "state": "firing", "activeAt": "2026-01-01T00:00:00Z"},
            {"labels": {"alertname": "NoResultsDuringMeasure", "severity": "critical"}, "state": "firing", "activeAt": "2026-01-01T00:00:00Z"},
            {"labels": {"alertname": "Inactive"}, "state": "inactive"},
        ]
        return httpx.Response(200, json={"status": "success", "data": {"alerts": alerts}})
    if request.url.path == "/api/v1/query":
        if "container_" in q:
            res = [{"metric": {"vm": "fog", "name": "decision"}, "value": [NOW, "0.25"]}]
        elif "broker_" in q:
            res = [{"metric": {"vm": "cloud"}, "value": [NOW, "3"]}]
        elif q.startswith("up{job=~"):
            res = [{"metric": {**labels(vm), "role": vm}, "value": [NOW, "1"]} for vm in ("edge1", "cloud")]
        elif "by (job)" in q:
            value = "2" if q.startswith("count") else "1"
            res = [{"metric": {"job": job}, "value": [NOW, value]} for job in ("node", "decision")]
        else:
            val = "1" if q.startswith("up{") else "42.5"
            res = [{"metric": labels(vm), "value": [NOW, val]} for vm in ("edge1", "cloud")]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": res}})
    if request.url.path == "/api/v1/query_range":
        start, end, step = (float(request.url.params[k]) for k in ("start", "end", "step"))
        vals, t = [], start
        while t <= end:
            if not (start + 10 * step <= t < start + 20 * step):
                vals.append([t, "12.5"])
            t += step
        res = [{"metric": labels("edge1"), "values": vals}]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": res}})
    return httpx.Response(404, json={"status": "error"})


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def settings(tmp_path):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
    (static / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    return Settings(
        session_secret="s" * 48,
        db_path=tmp_path / "test.db",
        prometheus_url="http://prom.test",
        static_dir=static,
        locales_dir=ROOT / "locales",
        start_background=False,
    )


@pytest.fixture
def app(settings, clock):
    application = create_app(settings, prom_transport=httpx.MockTransport(prom_handler), clock=clock)
    application.state.db.set_user("alice", hash_password(PASSWORD))
    return application


@pytest.fixture
def client(app):
    with TestClient(app, base_url="https://testserver") as c:
        yield c


@pytest.fixture
def auth_client(client):
    r = client.post("/login", json={"username": "alice", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return client


def sensor(device="dev-1", ts=NOW - 10, arch="edge", soil=40.0, msg_id=None, **kw):
    message = {"device_id": device, "arch": arch, "ts": ts, "soil_moisture": soil, "temp_c": 21.5, "humidity": 55.0,
               "source": "virtual", "msg_id": msg_id or f"r.{device}.{ts}"}
    message.update(kw)
    return message


def actuator(device="dev-1", ts=NOW - 5, arch="edge", action="open", msg_id="m-1", **kw):
    return {"device_id": device, "arch": arch, "ts": ts, "action": action, "reason": "threshold",
            "decision_ms": 12.5, "msg_id": msg_id, **kw}


def anomaly(device="dev-1", ts=NOW - 10, arch="edge", msg_id="a-1", is_anomaly=True):
    return {"device_id": device, "arch": arch, "ts": ts, "score": -0.3, "is_anomaly": is_anomaly, "msg_id": msg_id}


def power(device="n1", ts=NOW - 10, arch="fog", tls=False, power_mw=100.0, msg_id=None):
    return {"device_id": device, "ts": ts, "arch": arch, "tls": tls, "current_ma": 20.0, "voltage_v": 5.0,
            "power_mw": power_mw, "msg_id": msg_id or f"p.{device}.{ts}"}


def status(node="gateway-fog", ts=NOW - 10, wan_state="up", queue_len=0, **kw):
    return {"node": node, "ts": ts, "wan_state": wan_state, "queue_len": queue_len, **kw}


def result(msg_id="m-1", arch="fog", t_sensor=NOW - 1.0, profile="rural", devices=10):
    return {"msg_id": msg_id, "arch": arch, "profile": profile, "devices": devices, "t_sensor": t_sensor,
            "t_decision": t_sensor + 0.01, "t_actuator": t_sensor + 0.02}


def command(msg_id="m-1", ts=NOW - 5.5, action="open"):
    return {"action": action, "ts": ts, "msg_id": msg_id}


def feed(app, kind, message, key=None, broker="fog"):
    from agri_common import schema
    if key is None:
        key = message["arch"] if kind == "results" else schema.message_key(kind, message)
    return app.state.ingestor.handle_message(schema.topic_for(kind, key), json.dumps(message).encode(), broker)
