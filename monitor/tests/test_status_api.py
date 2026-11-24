import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.main import create_app

from .conftest import NOW, PASSWORD
from .test_status import TOPOLOGY


class FakeProm:
    def __init__(self):
        self.hub_up = False
        self.hub_history = False
        self.down: set[tuple[str, str]] = set()
        self.alerts: list[dict] = []
        self.fail = False
        self.calls: list[str] = []
        self.running: set[tuple[str, str]] = set()

    def rows(self):
        out = []
        for job, vms in TOPOLOGY["jobs"].items():
            for vm in vms:
                if vm == "hub":
                    up = self.hub_up
                elif job in ("decision", "gateway", "vsensors"):
                    up = (job, vm) in self.running
                else:
                    up = (job, vm) not in self.down
                out.append({"metric": {"job": job, "vm": vm, "role": vm, "instance": f"{vm}:1"},
                            "value": [NOW, "1" if up else "0"]})
        return out

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(503)
        query = request.url.params.get("query", "")
        self.calls.append(request.url.path + " " + query)
        if request.url.path == "/api/v1/alerts":
            return httpx.Response(200, json={"status": "success", "data": {"alerts": self.alerts}})
        if query == "up":
            result = self.rows()
        elif query.startswith("max_over_time(up"):
            result = [{"metric": {"vm": "hub"}, "value": [NOW, "1"]}] if self.hub_history else []
        elif "broker_messages_received" in query:
            result = [{"metric": {"vm": "fog"}, "value": [NOW, "140.5"]}, {"metric": {"vm": "cloud"}, "value": [NOW, "20"]}]
        elif "agri_wan_" in query:
            result = [{"metric": {"iface": "wan-a"}, "value": [NOW, "52000"]}, {"metric": {"iface": "wan-b"}, "value": [NOW, "48000"]}]
        else:
            result = []
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})


@pytest.fixture
def prom():
    return FakeProm()


@pytest.fixture
def status_client(tmp_path, settings, clock, prom):
    state = tmp_path / "state"
    state.mkdir()
    app = create_app(replace(settings, state_dir=state), prom_transport=httpx.MockTransport(prom), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/login", json={"username": "alice", "password": PASSWORD}).status_code == 200
        yield client, app, state


def up_calls(prom):
    return [call for call in prom.calls if call.endswith(" up")]


def test_idle_has_no_alerts_and_hub_not_provisioned(status_client):
    client, _, _ = status_client
    body = client.get("/api/status").json()
    assert body["available"] is True
    assert body["mode"] == "idle"
    assert body["alerts"] == []
    assert body["hub"]["state"] == "not_provisioned"
    assert {vm["vm"] for vm in body["vms"]} >= {"fog", "cloud", "edge1", "edge2", "router", "hub"}
    assert body["topology"]["layers"] == TOPOLOGY["layers"]
    assert body["broker_gate"]["connected"] is False


def test_status_is_cached_for_one_scrape_interval(status_client, clock, prom):
    client, app, _ = status_client
    client.get("/api/status")
    client.get("/api/status")
    assert len(up_calls(prom)) == 1
    clock.t += app.state.settings.scrape_interval_s
    client.get("/api/status")
    assert len(up_calls(prom)) == 2


def test_hub_is_remembered_once_seen(status_client, clock, prom):
    client, app, _ = status_client
    prom.hub_up = True
    assert client.get("/api/status").json()["hub"]["state"] == "up"
    prom.hub_up = False
    clock.t += 60
    assert client.get("/api/status").json()["hub"]["state"] == "unreachable"
    assert app.state.db.hub_seen() is not None


def test_hub_history_is_read_once_from_prometheus(status_client, clock, prom):
    client, _, _ = status_client
    prom.hub_history = True
    assert client.get("/api/status").json()["hub"]["state"] == "unreachable"
    clock.t += 60
    client.get("/api/status")
    assert len([call for call in prom.calls if "max_over_time" in call]) == 1


def test_fog_run_with_decision_down_is_an_alert(status_client, clock, prom):
    client, _, state = status_client
    prom.running = {(job, vm) for vm, jobs in TOPOLOGY["placement"]["services"]["fog"].items() for job in jobs}
    prom.running.discard(("decision", "fog"))
    (state / "current.json").write_text(json.dumps({"phase": "measure", "placement": "fog", "run_id": "r1",
                                                    "updated_at": NOW}), encoding="utf-8")
    body = client.get("/api/status").json()
    assert body["mode"] == "run"
    assert set(body["run"]) >= {"phase_started_at", "phase_ends_at", "condition", "done", "total"}
    assert [(a["vm"], a["code"], a.get("job")) for a in body["alerts"]] == [("fog", "service_down", "decision")]
    assert [g["vm"] for g in body["groups"]] == ["fog"]


def test_status_carries_link_rates_for_the_particles(status_client):
    client, _, _ = status_client
    rates = client.get("/api/status").json()["rates"]
    assert rates == {"field-net": 140.5, "wan-a": 52000.0, "wan-b": 48000.0, "brokers": {"fog": 140.5, "cloud": 20.0}}


def test_link_rates_are_empty_when_prometheus_fails(status_client, prom):
    client, _, _ = status_client
    prom.fail = True
    assert client.get("/api/status").json()["rates"] == {"field-net": None, "wan-a": None, "wan-b": None, "brokers": {}}


def test_rule_alerts_carry_vm_and_target(status_client, prom):
    client, _, _ = status_client
    prom.alerts = [
        {"labels": {"alertname": "FieldHeartbeatLost", "severity": "warning", "vm": "hub", "target": "n2"}, "state": "firing"},
        {"labels": {"alertname": "TargetDown", "severity": "warning", "vm": "hub"}, "state": "firing"},
    ]
    body = client.get("/api/status").json()
    assert [(a["vm"], a["name"]) for a in body["alerts"]] == [("n2", "FieldHeartbeatLost")]


def test_prometheus_down_still_answers(status_client, prom):
    client, _, _ = status_client
    prom.fail = True
    body = client.get("/api/status").json()
    assert body["available"] is False
    assert body["error"] == "prometheus_unavailable"
    assert body["vms"] == []
    assert body["mode"] == "idle"


def test_status_never_opens_a_broker_connection(status_client):
    client, app, state = status_client
    (state / "current.json").write_text(json.dumps({"phase": "warmup", "placement": "fog", "updated_at": NOW}),
                                        encoding="utf-8")
    app.state.gate.poll()
    client.get("/api/status")
    assert app.state.gate.state() == {"connected": False, "brokers": {"fog": False, "cloud": False, "hub": False}}
