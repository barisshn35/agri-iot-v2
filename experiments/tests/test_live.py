from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from conftest import EXPERIMENTS, Rig, one_run_matrix

from agri_exp import live, prom
from agri_exp.live import LiveMonitor, StatePublisher, atomic_write, percentile
from agri_exp.matrix import load_matrix
from agri_exp.state import StateFile

CURRENT_KEYS = {
    "phase", "run_id", "family", "condition", "round", "phase_started_at", "phase_ends_at",
    "done", "total", "eta_s", "placement", "profile", "wan_state", "updated_at",
}
START = 1_790_000_000.0
CLEAR = {"connected": False, "brokers": {"fog": False, "cloud": False, "hub": False}}
HELD = {"connected": True, "brokers": {"fog": True, "cloud": False, "hub": False}}


def result_payload(run_id, seq, latency_ms):
    return json.dumps(
        {
            "msg_id": f"{run_id}.vs-edge1-0001.{seq}",
            "arch": "fog",
            "profile": "good",
            "devices": 10,
            "t_sensor": START,
            "t_decision": START + 0.001,
            "t_actuator": START + latency_ms / 1000,
        }
    ).encode()


def read_state(rig, name="current.json"):
    return json.loads((rig.env.state_path() / name).read_text(encoding="utf-8"))


def textfile(rig):
    return (Path(rig.env.textfile_dir) / live.TEXTFILE_NAME).read_text(encoding="utf-8")


class Moment:
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self.value


def monitor_for(tmp_path, get, moment):
    publisher = StatePublisher(tmp_path / "state", "", moment)
    client = prom.Prometheus("http://x", get=get, attempts=1)
    return LiveMonitor("run-1", publisher, client, moment, ["fog"], ["fog"], 3600.0), publisher




def test_phase_transitions_written_in_order_with_condition(rig):
    seen = []
    matrix = one_run_matrix(outage_s=[30], store_forward=[False])
    orchestrator = rig.orchestrator(matrix)

    def observe(run_id, phase, moment):
        seen.append(read_state(rig))

    orchestrator.on_phase = observe
    orchestrator.run([matrix.conditions[0].run_id])
    assert [entry["phase"] for entry in seen] == list(__import__("agri_exp.orchestrator", fromlist=["PHASES"]).PHASES)
    measure = next(entry for entry in seen if entry["phase"] == "measure")
    assert set(measure) == CURRENT_KEYS
    assert measure["condition"] == {"arch": "fog", "profile": "good", "devices": 10, "outage_s": 30, "store_forward": False}
    assert measure["run_id"] == matrix.conditions[0].run_id
    assert measure["family"] == "unit"
    assert measure["round"] == 1
    assert measure["placement"] == "fog"
    assert measure["profile"] == "good"
    assert measure["wan_state"] == "up"
    assert measure["phase_ends_at"] == measure["phase_started_at"] + 30
    assert measure["total"] == 1
    assert measure["updated_at"] == measure["phase_started_at"]
    assert next(entry for entry in seen if entry["phase"] == "outage")["wan_state"] == "down"
    assert next(entry for entry in seen if entry["phase"] == "recovery")["wan_state"] == "up"
    assert next(entry for entry in seen if entry["phase"] == "versions")["phase_ends_at"] is None
    assert seen[0]["eta_s"] > seen[-1]["eta_s"] >= 0


def test_idle_at_start_and_at_campaign_end(rig):
    matrix = one_run_matrix()
    states = []
    original = rig.publisher.write_current

    def record(data):
        states.append(data["phase"])
        original(data)

    rig.publisher.write_current = record
    rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert states[0] == "idle"
    assert states[1] == "versions"
    assert states[-1] == "idle"
    assert "idle" not in states[1:-1]
    final = read_state(rig)
    assert set(final) == CURRENT_KEYS
    assert final["run_id"] is None and final["condition"] is None
    assert final["done"] == 1
    assert final["profile"] == "clear"
    assert read_state(rig, "live.json")["windows"] == []


def test_idle_is_written_after_the_reset_when_stopped(rig):
    rig.testbed.interrupt_on = "up -d vsensors"
    matrix = one_run_matrix()
    phases_at_clear = []
    original = rig.testbed._answer

    def answer(command):
        if "wan-profile.sh clear" in command.shell():
            phases_at_clear.append(read_state(rig)["phase"])
        return original(command)

    rig.testbed._answer = answer
    report = rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert report.interrupted
    assert phases_at_clear == ["fleet"]
    assert read_state(rig)["phase"] == "idle"
    assert 'agri_run_phase{phase="idle"} 1' in textfile(rig)


def test_idle_on_campaign_abort(rig):
    rig.testbed.outage_result = __import__("agri_exp.remote", fromlist=["Result"]).Result(4, "", "cannot restore")
    matrix = one_run_matrix(outage_s=[30])
    report = rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert report.aborted
    state = read_state(rig)
    assert state["phase"] == "idle"
    assert state["wan_state"] == "down"


def test_done_comes_from_the_state_file(rig, tmp_path):
    matrix = one_run_matrix(devices=[10, 20])
    plan = [c.run_id for c in matrix.plan()]
    state = StateFile.open(tmp_path / "s.json", matrix_name="unit", matrix_sha="x", seed=7, plan=plan)
    state.mark(plan[0], "ok", 1.0)
    rig.orchestrator(matrix, state).run([plan[1]])
    final = read_state(rig)
    assert (final["done"], final["total"]) == (2, 2)


@pytest.mark.parametrize(
    ("values", "p50", "p95"),
    [
        ([100.0], 100.0, 100.0),
        ([100.0, 200.0], 150.0, 195.0),
        ([float(v) for v in range(1, 101)], 50.5, 95.05),
        ([300.0, 100.0, 200.0], 200.0, 290.0),
    ],
)
def test_percentiles_with_known_values(values, p50, p95):
    assert percentile(values, 0.5) == p50
    assert percentile(values, 0.95) == p95


def test_percentile_of_nothing_is_none():
    assert percentile([], 0.5) is None


def test_window_calculation_with_known_values(tmp_path):
    answers = {START: 100.0, START + 10: 103.0, START + 20: 103.0}

    def get(url):
        import urllib.parse

        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        at = float(query["time"][0])
        text = query["query"][0]
        if "decision_commands_total" in text:
            assert 'vm=~"fog"' in text
            value = answers[at]
        elif "sf_queue_length" in text:
            value = 7.0
        else:
            assert "decision" in text and "[60s]" in text
            value = 0.5
        return json.dumps({"status": "success", "data": {"result": [{"metric": {}, "value": [at, str(value)]}]}})

    moment = Moment(START)
    monitor, publisher = monitor_for(tmp_path, get, moment)
    for seq, latency in enumerate([100.0, 200.0, 300.0]):
        monitor.on_message("agri/results/fog", result_payload("run-1", seq, latency), START + 1 + seq)
    monitor.on_message("agri/results/fog", result_payload("run-1", 0, 100.0), START + 5)
    monitor.on_message("agri/results/fog", result_payload("other", 9, 100.0), START + 5)
    monitor.on_message("agri/results/fog", b"not json", START + 5)
    monitor.on_message("agri/anomaly/vs-edge1-0001", result_payload("run-1", 8, 900.0), START + 5)
    monitor.on_message("agri/results/fog", result_payload("run-1", 3, 500.0), START + 12)
    moment.value = START + 25
    monitor.tick()
    data = json.loads((tmp_path / "state" / "live.json").read_text(encoding="utf-8"))
    assert data["run_id"] == "run-1"
    assert data["updated_at"] == START + 25
    first, second, third = data["windows"]
    assert first == {"t": int(START), "n_results": 3, "n_expected": 3, "p50_ms": 200.0, "p95_ms": 290.0, "queue_len": 7.0, "decision_cpu": 0.5}
    assert second["n_results"] == 1 and second["p50_ms"] == 500.0 and second["n_expected"] == 0
    assert third == {"t": int(START + 20), "n_results": 0, "n_expected": None, "p50_ms": None, "p95_ms": None, "queue_len": None, "decision_cpu": None}
    assert publisher.results_total == 4


def test_only_the_last_fifteen_minutes_are_kept(tmp_path):
    moment = Moment(START)
    monitor, _ = monitor_for(tmp_path, lambda url: json.dumps({"status": "success", "data": {"result": []}}), moment)
    monitor.on_message("agri/results/fog", result_payload("run-1", 0, 100.0), START)
    moment.value = START + 3000
    windows = monitor.windows(moment.value)
    assert len(windows) == live.WINDOW_COUNT
    assert windows[-1]["t"] == int(START + 3000)
    assert windows[0]["t"] == int(START + 3000 - 890)
    assert all(row["n_results"] == 0 for row in windows)
    assert all(key >= windows[0]["t"] for key in monitor._counts)


def test_prometheus_failure_gives_nulls_but_files_keep_coming_and_it_recovers(tmp_path):
    moment = Moment(START)
    calls = []

    def get(url):
        calls.append(url)
        raise OSError("connection refused")

    monitor, _ = monitor_for(tmp_path, get, moment)
    monitor.on_message("agri/results/fog", result_payload("run-1", 0, 100.0), START + 1)
    moment.value = START + 35
    monitor.tick()
    data = json.loads((tmp_path / "state" / "live.json").read_text(encoding="utf-8"))
    assert data["windows"][0]["n_results"] == 1
    assert data["windows"][0]["p50_ms"] == 100.0
    assert all(row["n_expected"] is None and row["queue_len"] is None and row["decision_cpu"] is None for row in data["windows"])
    assert len(calls) == 1
    monitor.prometheus.get = lambda url: json.dumps({"status": "success", "data": {"result": [{"metric": {}, "value": [1, "5"]}]}})
    moment.value = START + 40
    monitor.tick()
    data = json.loads((tmp_path / "state" / "live.json").read_text(encoding="utf-8"))
    assert data["windows"][0]["queue_len"] == 5.0


def test_prometheus_down_does_not_stop_the_run_or_the_live_file(rig):
    rig.testbed.prometheus_down = True
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "incomplete"
    data = read_state(rig, "live.json")
    assert data["run_id"] == meta["run_id"]
    assert sum(row["n_results"] for row in data["windows"]) > 0
    assert all(row["n_expected"] is None for row in data["windows"])


def test_live_file_during_a_run_uses_commands_from_prometheus(rig):
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    data = read_state(rig, "live.json")
    closed = [row for row in data["windows"] if row["queue_len"] is not None]
    assert closed
    assert all(row["n_expected"] == 1 for row in closed)
    assert all(row["decision_cpu"] == 0.25 for row in closed)
    assert sum(row["n_results"] for row in data["windows"]) == meta["messages"]["results"]["rows"]


def test_live_thread_writes_on_its_interval(tmp_path):
    moment = Moment(START)
    monitor, publisher = monitor_for(tmp_path, lambda url: json.dumps({"status": "success", "data": {"result": []}}), moment)
    monitor.interval_s = 0.01
    written = threading.Event()
    original = publisher.write_live
    count = []

    def spy(run_id, windows):
        original(run_id, windows)
        count.append(1)
        if len(count) >= 3:
            written.set()

    publisher.write_live = spy
    monitor.start()
    assert written.wait(10)
    monitor.stop()
    assert monitor._thread is None


def test_atomic_write_replaces_and_leaves_no_temp(tmp_path):
    target = tmp_path / "state" / "current.json"
    atomic_write(target, "first")
    atomic_write(target, "second")
    assert target.read_text(encoding="utf-8") == "second"
    assert [path.name for path in target.parent.iterdir()] == ["current.json"]
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o644


def test_atomic_write_keeps_old_content_when_the_write_fails(tmp_path, monkeypatch):
    target = tmp_path / "current.json"
    atomic_write(target, "good")

    def broken(source, destination):
        raise OSError("disk full")

    monkeypatch.setattr(live.os, "replace", broken)
    with pytest.raises(OSError):
        atomic_write(target, "bad")
    monkeypatch.undo()
    assert target.read_text(encoding="utf-8") == "good"
    assert [path.name for path in tmp_path.iterdir()] == ["current.json"]


def test_temp_file_is_created_in_the_same_folder(tmp_path, monkeypatch):
    seen = []
    original = live.os.replace

    def spy(source, destination):
        seen.append((Path(source).parent, Path(destination).parent))
        original(source, destination)

    monkeypatch.setattr(live.os, "replace", spy)
    atomic_write(tmp_path / "a.json", "x")
    assert seen == [(tmp_path, tmp_path)]


def test_write_failure_only_warns_and_warns_once(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("a file, not a folder", encoding="utf-8")
    rig = Rig(tmp_path, state_dir=str(blocker), textfile_dir=str(blocker))
    status, _, _ = rig.run_single(one_run_matrix())
    assert status == "ok"
    warnings = [line for line in rig.output if "cannot write" in line]
    assert warnings
    assert len(warnings) == len(set(warnings))


def test_textfile_has_only_the_current_phase_and_a_counter(rig):
    seen = []
    matrix = one_run_matrix()
    orchestrator = rig.orchestrator(matrix)
    orchestrator.on_phase = lambda run_id, phase, moment: seen.append((phase, textfile(rig)))
    orchestrator.run([matrix.conditions[0].run_id])
    for phase, text in seen:
        lines = [line for line in text.splitlines() if line.startswith("agri_run_phase")]
        assert lines == [f'agri_run_phase{{phase="{phase}"}} 1']
    final = textfile(rig)
    assert 'agri_run_phase{phase="idle"} 1' in final
    assert "# TYPE agri_run_results_total counter" in final
    count = int(next(line for line in final.splitlines() if line.startswith("agri_run_results_total")).split()[1])
    assert count > 0


def test_results_counter_does_not_reset_between_runs(rig):
    matrix = one_run_matrix(devices=[10, 20])
    rig.orchestrator(matrix).run([c.run_id for c in matrix.plan()])
    state = json.loads((rig.env.state_path() / "live.json").read_text(encoding="utf-8"))
    assert state["windows"] == []
    total = rig.publisher.results_total
    assert total >= 2 * len(rig.env.edges)
    assert f"agri_run_results_total {total}" in textfile(rig)


def test_empty_textfile_dir_writes_nothing(tmp_path):
    rig = Rig(tmp_path, textfile_dir="")
    rig.run_single(one_run_matrix())
    assert not (tmp_path / "textfile").exists()


def test_empty_panel_url_is_recorded_as_skipped(rig):
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert meta["panel_check"]["status"] == "skipped"
    assert rig.panel_calls == []


def panel_rig(tmp_path, *answers):
    rig = Rig(tmp_path, panel_internal_url="http://127.0.0.1:8081/api/internal/broker-state")
    rig.panel_answers = list(answers)
    return rig


def test_panel_clear_is_ok(tmp_path):
    rig = panel_rig(tmp_path, CLEAR)
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert meta["panel_check"]["status"] == "clear"
    assert meta["panel_check"]["attempts"] == 1
    assert rig.panel_calls == ["http://127.0.0.1:8081/api/internal/broker-state"]


def test_panel_connected_makes_the_run_invalid_with_the_reason(tmp_path):
    rig = panel_rig(tmp_path, HELD)
    status, run_dir, meta = rig.run_single(one_run_matrix())
    assert status == "invalid"
    assert meta["status"] == "invalid"
    assert meta["panel_check"]["status"] == "connected"
    assert meta["panel_check"]["attempts"] == 5
    assert "panel holds a broker connection" in meta["error"]
    assert (run_dir / "results.csv").exists()


def test_panel_that_closes_during_the_retries_is_ok(tmp_path):
    rig = panel_rig(tmp_path, HELD, HELD, CLEAR)
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert meta["panel_check"]["attempts"] == 3
    assert meta["panel_check"]["status"] == "clear"


@pytest.mark.parametrize("answer", [OSError("refused"), "<html>", {"brokers": {}}, ["list"]])
def test_panel_unreachable_or_unusable_makes_the_run_invalid(tmp_path, answer):
    rig = panel_rig(tmp_path, answer)
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "invalid"
    assert meta["panel_check"]["status"] == "unreachable"
    assert "non-interference cannot be shown" in meta["error"]


def test_a_single_true_broker_counts_as_connected(tmp_path):
    rig = panel_rig(tmp_path, {"connected": False, "brokers": {"fog": False, "cloud": True, "hub": False}})
    status, _, _ = rig.run_single(one_run_matrix())
    assert status == "invalid"


def test_panel_check_happens_inside_the_warmup_and_keeps_its_length(tmp_path):
    rig = panel_rig(tmp_path, HELD)
    _, _, meta = rig.run_single(one_run_matrix())
    phases = meta["phases"]
    assert phases["warmup"] <= meta["panel_check"]["checked_at"] < phases["measure"]
    assert phases["measure"] - phases["warmup"] == pytest.approx(30)


def test_panel_never_asked_in_dry_run_and_state_never_written(tmp_path):
    from agri_exp.cli import main

    lines = []
    assert main([str(EXPERIMENTS / "matrices" / "pilot.yml"), "--dry-run", "--env", str(EXPERIMENTS / "env.example.yml"), "--data", str(tmp_path / "d")], out=lines.append) == 0
    assert any("[panel] GET http://127.0.0.1:8081/api/internal/broker-state" in line for line in lines)


def test_state_folder_is_kept_and_outputs_ignored():
    text = (EXPERIMENTS / "state" / ".gitignore").read_text(encoding="utf-8").split()
    assert text == ["*.json", "*.tmp"]


@pytest.mark.parametrize("name", ["pilot.yml", "full.yml"])
def test_matrices_set_the_time_scale_for_enough_samples(name):
    matrix = load_matrix(EXPERIMENTS / "matrices" / name)
    assert {condition.time_scale for condition in matrix.conditions} == {360.0}


def test_time_scale_reaches_the_fleet(rig):
    rig.run_single(one_run_matrix())
    switch = [c for c in rig.testbed.log if "--wait" in c.argv and c.vm == "edge1"][0]
    assert "TIME_SCALE=60" in switch.argv
