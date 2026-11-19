from __future__ import annotations

from pathlib import Path

import pytest
from conftest import one_run_matrix

from agri_exp import collect
from agri_exp.matrix import RE_RUN_ID, MatrixError, build_matrix, load_matrix, make_run_id, summary_lines

MATRICES = Path(__file__).resolve().parents[1] / "matrices"


def switch_commands(rig, vm):
    return [command for command in rig.testbed.log if "--wait" in command.argv and command.vm == vm]


def settings_of(command):
    return dict(command.argv[index + 1].split("=", 1) for index, value in enumerate(command.argv) if value == "--set")


def test_anomaly_mode_defaults_to_thread_without_a_suffix():
    matrix = one_run_matrix()
    condition = matrix.conditions[0]
    assert condition.anomaly_mode == "thread" and condition.factors()["anomaly_mode"] == "thread"
    assert "ap1" not in condition.run_id
    process = one_run_matrix(anomaly_mode=["process"]).conditions[0]
    assert process.run_id == condition.run_id.replace("-k00", "-ap1-k00")
    base = {"arch": "edge", "profile": "rural", "devices": 100, "interval_s": 5.0, "outage_s": 600, "store_forward": False}
    assert make_run_id("outage", {**base, "sync": True, "anomaly_mode": "process"}, 2) == "outage-edge-rural-n100-i5-o600-sf0-sy1-ap1-k02"
    with pytest.raises(MatrixError):
        one_run_matrix(anomaly_mode=["fork"])


def test_an_experiment_name_may_repeat_while_run_ids_stay_unique():
    data = {
        "name": "unit",
        "seed": 7,
        "experiments": [
            {"name": "latency", "factors": {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5], "anomaly_mode": ["process"]}},
            {"name": "latency", "factors": {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5]}},
        ],
    }
    assert [c.run_id for c in build_matrix(data).conditions] == ["latency-fog-good-n10-i5-ap1-k00", "latency-fog-good-n10-i5-k00"]
    data["experiments"][1]["factors"]["anomaly_mode"] = ["process"]
    with pytest.raises(MatrixError, match="duplicate run ids"):
        build_matrix(data)


def test_procml_has_27_process_and_9_thread_runs():
    matrix = load_matrix(MATRICES / "procml.yml")
    conditions = matrix.conditions
    assert len(conditions) == 36 and matrix.condition_count() == 18
    process = [c for c in conditions if c.anomaly_mode == "process"]
    thread = [c for c in conditions if c.anomaly_mode == "thread"]
    assert len(process) == 27 and len(thread) == 9
    assert {c.rep for c in process} == {0, 1, 2} and {c.rep for c in thread} == {0}
    assert all(c.run_id.endswith(f"-ap1-k{c.rep:02d}") for c in process)
    assert all("ap1" not in c.run_id for c in thread)
    assert {(c.arch, c.devices, c.interval_s) for c in conditions} == {(a, n, 5.0) for a in ("edge", "fog", "cloud") for n in (10, 50, 100)}
    assert all(c.experiment == "latency" and c.profile == "good" and c.store_forward and not c.sync and not c.has_outage for c in conditions)
    assert all(RE_RUN_ID.fullmatch(c.run_id) for c in conditions)
    assert matrix.randomize and [c.run_id for c in matrix.plan()] != [c.run_id for c in conditions]
    assert [c.run_id for c in matrix.plan()] == [c.run_id for c in load_matrix(MATRICES / "procml.yml").plan()]
    assert "runs: 36" in summary_lines(matrix, matrix.plan())


def test_matrices_without_the_factor_keep_their_run_ids():
    for name in ("full.yml", "sync.yml", "pilot.yml"):
        matrix = load_matrix(MATRICES / name)
        assert all(c.anomaly_mode == "thread" and "ap1" not in c.run_id for c in matrix.conditions)


def test_check_anomaly_mode():
    process = [{"vm": "fog", "service": "decision", "verifiable": True, "anomaly_mode": "process"}]
    thread = [{"vm": "fog", "service": "decision", "verifiable": True, "anomaly_mode": "thread"}]
    unknown = [{"vm": "fog", "service": "decision", "verifiable": False, "anomaly_mode": None}]
    assert collect.check_anomaly_mode("process", process)["status"] == "pass"
    assert collect.check_anomaly_mode("thread", thread)["status"] == "pass"
    assert collect.check_anomaly_mode("process", thread)["problems"] == ["fog/decision scores in mode thread, expected process"]
    assert collect.check_anomaly_mode("thread", process)["status"] == "fail"
    assert collect.check_anomaly_mode("process", unknown)["status"] == "fail"
    assert collect.check_anomaly_mode("thread", unknown)["status"] == "unverified"


def test_process_run_sets_the_mode_and_verifies_it(rig):
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"], anomaly_mode=["process"]))
    assert status == "ok", (meta["error"], meta["gaps"])
    assert meta["run_id"].endswith("-ap1-k00") and meta["condition"]["anomaly_mode"] == "process"
    for vm in ("fog", "cloud", *rig.env.edges):
        assert settings_of(switch_commands(rig, vm)[0])["ANOMALY_MODE"] == "process"
    for edge in rig.env.edges:
        assert settings_of(switch_commands(rig, edge)[0])["DECISION_MEM_LIMIT"] == "320m"
    for vm in ("fog", "cloud"):
        assert "DECISION_MEM_LIMIT" not in settings_of(switch_commands(rig, vm)[0])
    check = meta["anomaly_mode_check"]
    assert check["status"] == "pass" and check["expected"] == "process"
    assert {(entry["vm"], entry["anomaly_mode"]) for entry in check["settings"]} == {(edge, "process") for edge in rig.env.edges}


def test_thread_run_passes_no_mode_setting(rig):
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    for vm in ("fog", "cloud", *rig.env.edges):
        assert "ANOMALY_MODE" not in settings_of(switch_commands(rig, vm)[0])
    assert meta["anomaly_mode_check"]["status"] == "pass"
    assert meta["anomaly_mode_check"]["settings"] == [{"vm": "fog", "service": "decision", "verifiable": True, "anomaly_mode": "thread"}]


def test_mode_mismatch_makes_the_run_invalid(rig):
    rig.testbed.forced_anomaly_mode = {"fog": "thread"}
    rig.testbed.config["anomaly_mode"] = "process"
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"], anomaly_mode=["process"]))
    assert status == "invalid"
    assert "anomaly mode check failed: fog/decision scores in mode thread, expected process" in meta["error"]


def test_thread_run_without_decision_series_is_not_failed_by_the_mode_check(rig):
    rig.testbed.no_sf_series = True
    _, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert meta["anomaly_mode_check"]["status"] == "unverified"
    assert "anomaly mode" not in (meta["error"] or "")


def test_process_run_outside_edge_keeps_the_memory_limits(rig):
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"], anomaly_mode=["process"]))
    assert status == "ok", meta["error"]
    for vm in ("fog", "cloud", *rig.env.edges):
        settings = settings_of(switch_commands(rig, vm)[0])
        assert settings["ANOMALY_MODE"] == "process" and "DECISION_MEM_LIMIT" not in settings
