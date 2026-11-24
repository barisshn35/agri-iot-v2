import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import status
from app.auth import hash_password
from app.main import create_app

from .conftest import NOW, PASSWORD
from .test_status import TOPOLOGY, current, run_targets


class NetProm:
    def __init__(self):
        self.profile = "rural"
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
            start, end, step = (float(request.url.params[k]) for k in ("start", "end", "step"))
            if query.startswith("ALERTS"):
                result = [
                    {"metric": {"alertname": "ClockOffsetHigh", "severity": "warning", "vm": "cloud", "alertstate": "firing"},
                     "values": [[t, "1"] for t in range(int(start), int(start) + 600, 60)]},
                    {"metric": {"alertname": "TargetDown", "severity": "warning", "vm": "hub", "alertstate": "firing"},
                     "values": [[t, "1"] for t in range(int(end) - 120, int(end) + 1, 60)]},
                ]
            else:
                result = [{"metric": {"__name__": "agri_wan_tx_bytes_total", "iface": "wan-a"},
                           "values": [[start, "1000"], [end, "2000"]]}]
            return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})
        if "agri_router_profile_info" in query:
            result = [{"metric": {"profile": self.profile}, "value": [NOW, "1"]}] if self.profile else []
        elif "agri_wan_" in query and "rate(" in query and "__name__" in query and "sum by (iface)" not in query:
            result = [
                {"metric": {"__name__": "agri_wan_tx_bytes_total", "iface": "wan-a"}, "value": [NOW, "52000"]},
                {"metric": {"__name__": "agri_wan_rx_bytes_total", "iface": "wan-a"}, "value": [NOW, "8000"]},
                {"metric": {"__name__": "agri_wan_tx_bytes_total", "iface": "wan-b"}, "value": [NOW, "48000"]},
            ]
        elif query == 'up{job="node"}':
            result = [{"metric": {"vm": "fog"}, "value": [NOW, "1"]}]
        elif "node_timex_frequency_adjustment_ratio" in query:
            result = [{"metric": {"vm": "fog"}, "value": [NOW, "3.5"]}]
        else:
            result = []
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})


@pytest.fixture
def prom():
    return NetProm()


@pytest.fixture
def net_client(tmp_path, settings, clock, prom):
    state = tmp_path / "state"
    state.mkdir()
    app = create_app(replace(settings, state_dir=state, run_data_dir=tmp_path / "data"),
                     prom_transport=httpx.MockTransport(prom), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/login", json={"username": "alice", "password": PASSWORD}).status_code == 200
        yield client, app, state


def test_profile_mismatch_during_a_run_is_an_alert_on_the_router():
    cur = {**current("measure", "fog"), "profile": "poor"}
    view = status.build(TOPOLOGY, run_targets("fog"), cur, hub_seen=False, rule_alerts=[], router_profile="rural")
    alerts = [(a["vm"], a["code"]) for a in view["alerts"]]
    assert alerts == [("router", "profile_mismatch")]
    assert view["alerts"][0]["expected"] == "poor" and view["alerts"][0]["actual"] == "rural"


@pytest.mark.parametrize("cur, actual", [
    ({**current("measure", "fog"), "profile": "rural"}, "rural"),
    ({**current("idle"), "profile": "poor"}, "rural"),
    ({**current("measure", "fog"), "profile": "poor"}, None),
])
def test_no_profile_alert_when_matching_idle_or_unknown(cur, actual):
    view = status.build(TOPOLOGY, run_targets("fog"), cur, hub_seen=False, rule_alerts=[], router_profile=actual)
    assert view["alerts"] == []


def test_network_reports_profile_rates_and_series(net_client):
    client, _, state = net_client
    (state / "current.json").write_text(json.dumps({"phase": "measure", "placement": "fog", "profile": "poor",
                                                    "wan_state": "up", "updated_at": NOW}), encoding="utf-8")
    body = client.get("/api/network?range=1h").json()
    assert body["profile"] == {"expected": "poor", "actual": "rural", "match": False}
    assert body["wan"]["wan-a"] == {"tx": 52000.0, "rx": 8000.0}
    assert body["wan"]["wan-b"] == {"tx": 48000.0, "rx": None}
    assert body["series"]["series"][0]["name"] == "wan-a tx"
    assert body["wan_state"] == "up"
    assert body["profile_check"] is None


def test_network_profile_match_is_null_while_idle_or_unknown(net_client, prom):
    client, _, _ = net_client
    assert client.get("/api/network").json()["profile"]["match"] is None
    prom.profile = None
    assert client.get("/api/network").json()["profile"]["actual"] is None


def test_network_tolerates_prometheus_failure(net_client, prom):
    client, _, _ = net_client
    prom.fail = True
    body = client.get("/api/network").json()
    assert body["available"] is False
    assert body["wan"] == {"wan-a": {"tx": None, "rx": None}, "wan-b": {"tx": None, "rx": None}}


def test_alert_history_turns_series_into_intervals(net_client, prom):
    client, _, _ = net_client
    body = client.get("/api/alerts/history").json()
    assert body["available"] is True and body["window_s"] == 86400
    by_name = {item["name"]: item for item in body["items"]}
    clock_alert = by_name["ClockOffsetHigh"]
    assert clock_alert["end"] is not None and clock_alert["end"] - clock_alert["start"] == 540
    assert clock_alert["folded"] is False
    assert by_name["TargetDown"]["end"] is None and by_name["TargetDown"]["folded"] is True
    assert [item["name"] for item in body["items"]] == ["TargetDown", "ClockOffsetHigh"]


def test_alert_history_is_cached(net_client, prom):
    client, _, _ = net_client
    client.get("/api/alerts/history")
    client.get("/api/alerts/history")
    assert len([c for c in prom.calls if "ALERTS" in c]) == 1


def test_vms_report_clock_frequency_in_ppm(net_client):
    client, _, _ = net_client
    rows = client.get("/api/vms").json()["vms"]
    assert rows[0]["vm"] == "fog" and rows[0]["freq_ppm"] == 3.5


def test_new_routes_need_login(client):
    for path in ("/api/network", "/api/alerts/history"):
        assert client.get(path).status_code == 401
