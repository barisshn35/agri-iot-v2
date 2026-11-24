from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.field import field_nodes
from app.main import create_app

from .conftest import NOW, PASSWORD, actuator, feed, power, sensor, status


class FieldProm:
    def __init__(self):
        self.calls: list[str] = []
        self.fail = False
        self.hub_up = True
        self.hub_down_jobs: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(503)
        query = request.url.params.get("query", "")
        self.calls.append(query)
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"status": "success", "data": {"alerts": []}})
        if query.startswith('{__name__=~"nodewatch_'):
            result = [
                {"metric": {"__name__": "nodewatch_node_up", "target": "n1"}, "value": [NOW, "1"]},
                {"metric": {"__name__": "nodewatch_last_seen_timestamp_seconds", "target": "n1"}, "value": [NOW, str(NOW - 4)]},
                {"metric": {"__name__": "nodewatch_node_up", "target": "n2"}, "value": [NOW, "0"]},
                {"metric": {"__name__": "nodewatch_last_seen_timestamp_seconds", "target": "n2"}, "value": [NOW, str(NOW - 95)]},
            ]
        elif query == "up":
            result = [{"metric": {"job": job, "vm": "hub"},
                       "value": [NOW, "1" if self.hub_up and job not in self.hub_down_jobs else "0"]}
                      for job in ("node", "mosquitto-exporter", "nodewatch")]
        else:
            result = []
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})


@pytest.fixture
def prom():
    return FieldProm()


@pytest.fixture
def field_client(tmp_path, settings, clock, prom):
    state = tmp_path / "state"
    state.mkdir()
    app = create_app(replace(settings, state_dir=state), prom_transport=httpx.MockTransport(prom), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/login", json={"username": "alice", "password": PASSWORD}).status_code == 200
        yield client, app


def seed_two_nodes(app):
    feed(app, "sensor", sensor(device="n1", arch="fog", soil=31.5, soil_moisture_30=38.0, soil_temp_c=14.2, source="esp32"))
    feed(app, "sensor", {"device_id": "n2", "arch": "fog", "ts": NOW - 8, "source": "esp32", "msg_id": "r.n2.1",
                         "temp_c": 18.4, "humidity": 61.0, "pressure_hpa": 1012.3, "lux": 18200.0,
                         "sensor_faults": ["rain"]})
    feed(app, "status", status(node="n1", uptime_s=3600, buffer_len=0, wifi_rssi=-61), key="n1")
    feed(app, "status", status(node="n2", uptime_s=1800, buffer_len=2, wifi_rssi=-74), key="n2")
    feed(app, "power", power(device="n1", power_mw=412.0))
    feed(app, "actuator", actuator(device="n1", arch="fog", action="open", msg_id="c.n1.1"))


def test_two_nodes_carry_every_contract_field(field_client):
    client, app = field_client
    seed_two_nodes(app)
    body = client.get("/api/field/nodes").json()
    n1, n2 = body["devices"]["n1"], body["devices"]["n2"]
    assert n1["reading"]["soil_moisture"] == 31.5
    assert n1["reading"]["soil_moisture_30"] == 38.0
    assert n1["reading"]["soil_temp_c"] == 14.2
    assert n1["power"] == {"ts": NOW - 10, "current_ma": 20.0, "voltage_v": 5.0, "power_mw": 412.0, "tls": False}
    assert n1["valve"]["action"] == "open" and n1["valve"]["flow"] is True
    assert n1["heartbeat"]["wifi_rssi"] == -61
    assert n2["reading"]["lux"] == 18200.0
    assert n2["reading"]["sensor_faults"] and n2["reading"]["rain"] is None
    assert n2["power"] is None
    assert n2["last_seen"] == NOW - 8


def test_missing_fields_are_null_never_zero(field_client):
    client, app = field_client
    feed(app, "sensor", {"device_id": "n1", "arch": "fog", "ts": NOW - 5, "source": "esp32", "msg_id": "r.n1.x",
                         "soil_moisture": 20.0})
    body = client.get("/api/field/nodes").json()
    reading = body["devices"]["n1"]["reading"]
    assert reading["soil_temp_c"] is None and reading["soil_moisture_30"] is None
    assert body["devices"]["n2"]["reading"] is None
    assert body["devices"]["n2"]["last_seen"] is None
    assert body["devices"]["n1"]["valve"] is None


def test_no_flow_suffix_marks_the_pump_without_flow(field_client):
    client, app = field_client
    feed(app, "actuator", actuator(device="n1", arch="fog", action="open", msg_id="c.n1.2.no_flow"))
    assert client.get("/api/field/nodes").json()["devices"]["n1"]["valve"]["flow"] is False


def test_live_part_comes_from_nodewatch_and_hub_targets(field_client, prom):
    client, _ = field_client
    live = client.get("/api/field/nodes").json()["live"]
    assert live["available"] is True
    assert live["nodewatch"]["n1"] == {"up": True, "last_seen": NOW - 4}
    assert live["nodewatch"]["n2"] == {"up": False, "last_seen": NOW - 95}
    assert live["hub"] == {"state": "up", "tunnel": True, "broker": True, "nodewatch": True}


def test_live_part_is_cached_and_survives_prometheus_failure(field_client, prom, clock):
    client, app = field_client
    client.get("/api/field/nodes")
    client.get("/api/field/nodes")
    assert len([c for c in prom.calls if c.startswith('{__name__=~"nodewatch_')]) == 1
    prom.fail = True
    clock.t += app.state.settings.scrape_interval_s
    body = client.get("/api/field/nodes").json()
    assert body["live"]["available"] is False
    assert body["live"]["nodewatch"] == {}
    assert body["devices"]["n1"]["heartbeat"] is None


def test_unreachable_hub_shows_tunnel_broker_and_nodewatch_down(field_client, prom):
    client, app = field_client
    app.state.db.mark_hub_seen(NOW - 3600)
    prom.hub_up = False
    assert client.get("/api/field/nodes").json()["live"]["hub"] == {
        "state": "unreachable", "tunnel": False, "broker": False, "nodewatch": False}


def test_hub_never_seen_is_not_provisioned_and_nothing_is_down(field_client, prom):
    client, _ = field_client
    prom.hub_up = False
    assert client.get("/api/field/nodes").json()["live"]["hub"] == {
        "state": "not_provisioned", "tunnel": None, "broker": None, "nodewatch": None}


def test_hub_up_reports_each_target(field_client, prom):
    client, _ = field_client
    prom.hub_down_jobs = {"nodewatch"}
    assert client.get("/api/field/nodes").json()["live"]["hub"] == {
        "state": "up", "tunnel": True, "broker": True, "nodewatch": False}


def test_field_nodes_works_without_the_app(app):
    data = field_nodes(app.state.db, NOW, 60)
    assert set(data["devices"]) == {"n1", "n2"}
    assert data["devices"]["n1"]["power"] is None
