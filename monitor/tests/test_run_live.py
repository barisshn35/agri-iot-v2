import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.main import create_app

from .conftest import NOW, PASSWORD


class RunProm:
    def __init__(self, detected="42", injected="50"):
        self.calls: list[str] = []
        self.detected = detected
        self.injected = injected
        self.fail = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(503)
        query = request.url.params.get("query", "")
        self.calls.append(query)
        if "decision_anomalies_total" in query and self.detected is not None:
            result = [{"metric": {}, "value": [NOW, self.detected]}]
        elif "vs_anomalies_injected_total" in query and self.injected is not None:
            result = [{"metric": {}, "value": [NOW, self.injected]}]
        else:
            result = []
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})


def make_client(tmp_path, settings, clock, prom):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    app = create_app(replace(settings, state_dir=state, run_data_dir=tmp_path / "data"),
                     prom_transport=httpx.MockTransport(prom), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    client = TestClient(app, base_url="https://testserver")
    client.__enter__()
    assert client.post("/login", json={"username": "alice", "password": PASSWORD}).status_code == 200
    return client, app, state


@pytest.fixture
def run_env(tmp_path, settings, clock):
    prom = RunProm()
    client, app, state = make_client(tmp_path, settings, clock, prom)
    yield client, app, state, prom
    client.__exit__(None, None, None)


def test_anomaly_coverage_is_detected_over_injected(run_env):
    client, _, _, _ = run_env
    anomalies = client.get("/api/run/live").json()["anomalies"]
    assert anomalies == {"available": True, "window_s": 600, "detected": 42.0, "injected": 50.0, "coverage": 0.84}


def test_anomaly_coverage_without_injection_is_null(tmp_path, settings, clock):
    client, _, _ = make_client(tmp_path, settings, clock, RunProm(detected="0", injected="0"))
    anomalies = client.get("/api/run/live").json()["anomalies"]
    assert anomalies["coverage"] is None and anomalies["injected"] == 0.0
    client.__exit__(None, None, None)


def test_anomaly_query_is_cached_and_tolerates_failure(run_env, clock):
    client, app, _, prom = run_env
    client.get("/api/run/live")
    client.get("/api/run/live")
    assert len([c for c in prom.calls if "decision_anomalies_total" in c]) == 1
    prom.fail = True
    clock.t += app.state.settings.scrape_interval_s
    anomalies = client.get("/api/run/live").json()["anomalies"]
    assert anomalies["available"] is False and anomalies["coverage"] is None


def test_windows_still_come_from_live_json(run_env):
    client, _, state, _ = run_env
    (state / "live.json").write_text(json.dumps({"run_id": "r1", "windows": [
        {"t": NOW - 20, "n_results": 100, "n_expected": 110, "p50_ms": 80.0, "p95_ms": 210.0, "queue_len": 3, "decision_cpu": 0.4},
        {"t": NOW - 10, "n_results": 120, "n_expected": 110, "p50_ms": 85.0, "p95_ms": 230.0, "queue_len": 5, "decision_cpu": 0.5},
    ]}), encoding="utf-8")
    body = client.get("/api/run/live").json()
    assert body["indicative"] is True
    assert [w["p95_ms"] for w in body["windows"]] == [210.0, 230.0]


def test_live_names_the_latest_campaign_matrix(run_env):
    client, app, _, _ = run_env
    assert client.get("/api/run/live").json()["matrix"] is None
    (app.state.settings.run_data_dir / "pilot").mkdir(parents=True)
    assert client.get("/api/run/live").json()["matrix"] == "pilot"
