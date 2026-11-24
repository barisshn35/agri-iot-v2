from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.main import create_app
from app.resources import flags

from .conftest import NOW, PASSWORD
from .test_status import TOPOLOGY

VALUES = {
    "node_load1": {"fog": 1.5, "cloud": 0.2},
    'mode="idle"}) ': {},
    "count by": {"fog": 2, "cloud": 4},
    "MemTotal_bytes{job=\"node\"})": {"fog": 4e9, "cloud": 8e9},
    "MemAvailable_bytes{job=\"node\"})": {"fog": 1e9, "cloud": 6e9},
    "node_filesystem_size_bytes": {"fog": 30e9, "cloud": 40e9},
    "node_filesystem_avail_bytes{job=\"node\",mountpoint": {"fog": 3e9, "cloud": 30e9},
    "node_boot_time_seconds": {"fog": NOW - 3600, "cloud": NOW - 86400},
    "mode=\"idle\"}[": {"fog": 91.0, "cloud": 12.0},
    "MemAvailable_bytes{job=\"node\"} /": {"fog": 75.0, "cloud": 25.0},
}


class ResProm:
    def __init__(self):
        self.calls: list[str] = []
        self.fail = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(503)
        query = request.url.params.get("query", "")
        self.calls.append(request.url.path + " " + query)
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"status": "success", "data": {"alerts": []}})
        if request.url.path == "/api/v1/query_range":
            start, end = float(request.url.params["start"]), float(request.url.params["end"])
            result = [{"metric": {"vm": "fog"}, "values": [[start, "40"], [end, "91"]]}]
            return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})
        if query == 'up{job="node"}' or query == "up":
            result = [{"metric": {"vm": vm, "job": "node"}, "value": [NOW, "1"]} for vm in ("fog", "cloud")]
        elif "container_cpu" in query:
            result = [{"metric": {"vm": "fog", "name": n}, "value": [NOW, c]} for n, c in (("decision", "0.8"), ("gateway", "0.1"), ("mosquitto", "0.3"))]
        elif "container_memory" in query:
            result = [{"metric": {"vm": "fog", "name": n}, "value": [NOW, "1e8"]} for n in ("decision", "gateway", "mosquitto")]
        else:
            values = next((v for key, v in VALUES.items() if key in query), None)
            result = [{"metric": {"vm": vm}, "value": [NOW, str(x)]} for vm, x in (values or {}).items()]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})


@pytest.fixture
def prom():
    return ResProm()


@pytest.fixture
def res_client(tmp_path, settings, clock, prom):
    state = tmp_path / "state"
    state.mkdir()
    app = create_app(replace(settings, state_dir=state), prom_transport=httpx.MockTransport(prom), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/login", json={"username": "alice", "password": PASSWORD}).status_code == 200
        yield client, app


def server(body, name):
    return next(s for s in body["servers"] if s["vm"] == name)


def test_servers_follow_topology_order_without_field_devices(res_client):
    client, _ = res_client
    body = client.get("/api/resources").json()
    expected = [n["name"] for n in TOPOLOGY["nodes"] if n["kind"] != "esp32"]
    assert [s["vm"] for s in body["servers"]] == expected


def test_server_card_values(res_client):
    client, _ = res_client
    fog = server(client.get("/api/resources").json(), "fog")
    assert fog["cpu"] == 91.0
    assert fog["cores"] == 2 and fog["load1"] == 1.5
    assert fog["ram_total"] == 4e9 and fog["ram_used"] == 3e9
    assert fog["disk_total"] == 30e9 and fog["disk_used"] == 27e9
    assert fog["uptime_s"] == 3600
    assert fog["containers"]["count"] == 3
    assert [c["name"] for c in fog["containers"]["top"]] == ["decision", "mosquitto"]
    assert fog["history"]["cpu"][-1][1] == 91.0


def test_missing_metrics_are_null(res_client):
    client, _ = res_client
    router = server(client.get("/api/resources").json(), "router")
    assert router["cpu"] is None and router["ram_total"] is None and router["uptime_s"] is None
    assert router["containers"] == {"count": 0, "top": []}
    assert router["flags"] == []


def test_flags_mark_hot_resources():
    assert flags({"cpu": 91.0, "ram_pct": 75.0, "disk_pct": 90.0, "steal": 1.0, "offset_ms": 0.2}) == [
        {"metric": "cpu", "level": "warning"}, {"metric": "disk_pct", "level": "warning"},
    ]
    assert flags({"cpu": 99.0, "ram_pct": 98.0, "disk_pct": None, "steal": 12.0, "offset_ms": -2.5}) == [
        {"metric": "cpu", "level": "critical"}, {"metric": "ram_pct", "level": "critical"},
        {"metric": "steal", "level": "critical"}, {"metric": "offset_ms", "level": "warning"},
    ]
    assert flags({"cpu": None, "ram_pct": None, "disk_pct": None, "steal": None, "offset_ms": None}) == []


def test_resources_are_cached_for_one_scrape_interval(res_client, prom, clock):
    client, app = res_client
    client.get("/api/resources")
    count = len(prom.calls)
    client.get("/api/resources")
    assert len(prom.calls) == count
    clock.t += app.state.settings.scrape_interval_s
    client.get("/api/resources")
    assert len(prom.calls) > count


def test_resources_survive_prometheus_failure(res_client, prom):
    client, _ = res_client
    prom.fail = True
    body = client.get("/api/resources").json()
    assert body["available"] is False and body["servers"] == []


def test_resources_need_login(client):
    assert client.get("/api/resources").status_code == 401
