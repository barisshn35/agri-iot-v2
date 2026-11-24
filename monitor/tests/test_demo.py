import json
from pathlib import Path

import pytest

from app import status
from dev import demo

from .test_status import TOPOLOGY

SCENARIOS = sorted(demo.SCENARIO_DIR.glob("*.json"))


def test_scenarios_exist():
    assert {path.stem for path in SCENARIOS} >= {"idle", "fog-run", "fog-run-faults", "hub-unreachable",
                                                  "cloud-outage-run", "field-two-nodes"}


def test_outage_scenario_writes_live_windows_with_the_outage_tail():
    scenario = demo.load_scenario("cloud-outage-run")
    live = demo.live_of(scenario, now=10_000.0)
    windows = live["windows"]
    assert len(windows) == 60
    assert windows[-1]["t"] == 10_000.0
    tail = [w for w in windows if w["t"] > 10_000.0 - 80]
    head = [w for w in windows if w["t"] <= 10_000.0 - 80]
    assert min(w["queue_len"] for w in tail) > max(w["queue_len"] for w in head)
    assert all(w["n_results"] < w["n_expected"] for w in tail)
    assert demo.current_of(scenario, now=10_000.0)["condition"]["outage_s"] == 120
    assert demo.live_of(demo.load_scenario("idle"), now=1.0) is None


def test_demo_prometheus_answers_anomalies_and_nodewatch():
    outage = demo.load_scenario("cloud-outage-run")
    detected = demo.prom_answer(TOPOLOGY, outage, "/api/v1/query", {"query": "sum(increase(decision_anomalies_total[600s]))"}, 0.0)
    injected = demo.prom_answer(TOPOLOGY, outage, "/api/v1/query", {"query": "sum(increase(vs_anomalies_injected_total[600s]))"}, 0.0)
    assert detected["data"]["result"][0]["value"][1] == "37"
    assert injected["data"]["result"][0]["value"][1] == "44"
    field = demo.load_scenario("field-two-nodes")
    answer = demo.prom_answer(TOPOLOGY, field, "/api/v1/query", {"query": '{__name__=~"nodewatch_node_up|nodewatch_last_seen_timestamp_seconds"}'}, 100.0)
    rows = {(r["metric"]["__name__"], r["metric"]["target"]): r["value"][1] for r in answer["data"]["result"]}
    assert rows[("nodewatch_node_up", "n1")] == "1"
    assert rows[("nodewatch_last_seen_timestamp_seconds", "n2")] == "91.0"


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_scenario_matches_its_expectation(path, tmp_path):
    scenario = demo.load_scenario(path.stem)
    targets = [{"job": r["metric"]["job"], "vm": r["metric"]["vm"], "up": r["value"][1] == "1"}
               for r in demo.up_rows(TOPOLOGY, scenario, 0.0)]
    current = demo.current_of(scenario, now=1000.0)
    state = tmp_path / "state"
    demo.write_current(state, current)
    from app.runstate import RunState
    read = RunState(state, 30).current(1000.0)
    rules = [{"name": a["labels"]["alertname"], "severity": a["labels"].get("severity", ""), "state": a["state"],
              "vm": a["labels"].get("vm", ""), "target": a["labels"].get("target", "")} for a in scenario["alerts"]]
    view = status.build(TOPOLOGY, targets, read, hub_seen=scenario["hub"]["history"], rule_alerts=rules,
                        router_profile=scenario.get("router_profile"))
    expect = scenario["expect"]
    assert view["mode"] == expect["mode"]
    assert view["hub"]["state"] == expect["hub"]
    assert [[a["vm"], a["code"], a.get("job")] for a in view["alerts"]] == expect["alerts"]


def test_demo_prometheus_answers_up_history_and_alerts():
    scenario = demo.load_scenario("hub-unreachable")
    answer = demo.prom_answer(TOPOLOGY, scenario, "/api/v1/query", {"query": 'max_over_time(up{vm="hub"}[30d])'}, 0.0)
    assert answer["data"]["result"][0]["value"][1] == "1"
    answer = demo.prom_answer(TOPOLOGY, scenario, "/api/v1/alerts", {}, 0.0)
    assert answer["data"]["alerts"] == []
    assert demo.prom_answer(TOPOLOGY, scenario, "/api/v1/query", {"query": "rate(x[1m])"}, 0.0) is None


def test_idle_scenario_removes_the_state_file(tmp_path):
    state = tmp_path / "state"
    demo.write_current(state, {"phase": "measure"})
    demo.write_current(state, None)
    assert not (state / "current.json").exists()


def test_running_scenario_is_never_stale():
    current = demo.current_of(demo.load_scenario("fog-run"), now=5000.0)
    assert current["updated_at"] == 5000.0
    assert current["phase_ends_at"] > 5000.0
    assert json.loads(json.dumps(current))["placement"] == "fog"
    assert Path(demo.SCENARIO_DIR).is_dir()
