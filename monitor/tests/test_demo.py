import json
from pathlib import Path

import pytest

from app import status
from dev import demo

from .test_status import TOPOLOGY

SCENARIOS = sorted(demo.SCENARIO_DIR.glob("*.json"))


def test_scenarios_exist():
    assert {path.stem for path in SCENARIOS} >= {"idle", "fog-run", "fog-run-faults", "hub-unreachable"}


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
    view = status.build(TOPOLOGY, targets, read, hub_seen=scenario["hub"]["history"], rule_alerts=rules)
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
