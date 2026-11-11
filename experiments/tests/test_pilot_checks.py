from __future__ import annotations

import csv

import pytest
from conftest import one_run_matrix

OUTAGE = {"outage_s": [30], "store_forward": [True]}


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def clock_warnings(meta, vm):
    return [warning for warning in meta["warnings"] if warning.startswith(f"clock: {vm} ")]


def test_one_wild_raw_sample_does_not_fail_the_run(rig):
    rig.testbed.source_offsets["edge1"] = 0.017781
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    end = meta["clock_offset"]["end"]["edge1"]
    assert end["last_sample_ms"] == pytest.approx(17.781)
    assert end["offset_ms"] == pytest.approx(0.12) and end["std_dev_ms"] == pytest.approx(0.032)
    assert end["ok"] is True
    assert clock_warnings(meta, "edge1") == []
    assert meta["clock_offset"]["max_abs_offset_ms"] == pytest.approx(0.12)


@pytest.mark.parametrize(
    "arch,factors,path",
    [
        ("edge", {}, ["edge1", "edge2"]),
        ("fog", {}, ["edge1", "edge2", "fog"]),
        ("cloud", {}, ["edge1", "edge2", "cloud"]),
        ("fog", OUTAGE, ["edge1", "edge2", "fog", "router", "monitoring"]),
    ],
)
def test_window_check_records_the_timestamp_path(rig, arch, factors, path):
    status, _, meta = rig.run_single(one_run_matrix(arch=[arch], **factors))
    assert status == "ok"
    window = meta["clock_window"]
    assert window["status"] == "pass" and window["path"] == path
    assert set(window["vms"]) == {"cloud", "fog", "edge1", "edge2", "router", "monitoring"}
    assert {vm for vm, entry in window["vms"].items() if entry["on_path"]} == set(path)
    assert window["vms"]["edge1"]["max_abs_offset_ms"] == pytest.approx(0.03)
    assert window["vms"]["edge1"]["sync_status_min"] == 1.0


def test_window_queries_cover_the_measure_window(rig):
    _, _, meta = rig.run_single(one_run_matrix())
    seconds = round(meta["window"]["seconds"])
    assert rig.testbed.timex_queries
    assert all(f"[{seconds}s]" in query and 'job="node"' in query for query in rig.testbed.timex_queries)
    assert {name for name in ("node_timex_offset_seconds", "node_timex_sync_status", "node_timex_estimated_error_seconds") if any(name in query for query in rig.testbed.timex_queries)} == {
        "node_timex_offset_seconds",
        "node_timex_sync_status",
        "node_timex_estimated_error_seconds",
    }


@pytest.mark.parametrize("vm,low,high", [("fog", -0.0002, 0.0015), ("edge2", -0.0021, 0.0001)])
def test_window_offset_above_1_ms_on_the_path_makes_the_run_invalid(rig, vm, low, high):
    rig.testbed.timex[vm] = (low, high)
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "invalid"
    worst = max(abs(low), abs(high)) * 1000
    assert meta["clock_window"]["status"] == "fail"
    assert f"{vm} offset up to {worst:.3f} ms" in meta["error"]
    assert "clock above 1 ms on the timestamp path during the window" in meta["error"]


def test_window_offset_off_the_path_is_only_a_warning(rig):
    rig.testbed.timex["cloud"] = (-0.0001, 0.0042)
    rig.testbed.timex["router"] = (-0.0050, 0.0)
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert meta["clock_window"]["status"] == "pass"
    assert "clock window: cloud offset up to 4.200 ms, off the timestamp path" in meta["warnings"]
    assert "clock window: router offset up to 5.000 ms, off the timestamp path" in meta["warnings"]


def test_router_counts_only_in_outage_runs(rig):
    rig.testbed.timex["router"] = (-0.0050, 0.0)
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"], **OUTAGE))
    assert status == "invalid"
    assert "router offset up to 5.000 ms" in meta["error"]


def test_unsynchronised_vm_on_the_path_makes_the_run_invalid(rig):
    rig.testbed.timex_unsynced.add("edge1")
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "invalid"
    assert "edge1 not synchronised (node_timex_sync_status 0)" in meta["error"]


def test_missing_timex_series_on_the_path_is_incomplete(rig):
    rig.testbed.timex_missing.add("cloud")
    status, _, meta = rig.run_single(one_run_matrix(arch=["cloud"]))
    assert status == "incomplete"
    assert meta["clock_window"]["status"] == "incomplete"
    assert {"kind": "clock_window", "detail": "cloud: no node_timex series in the window"} in meta["gaps"]


def test_missing_timex_series_off_the_path_is_a_warning(rig):
    rig.testbed.timex_missing.add("cloud")
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    assert "clock window: cloud: no node_timex series in the window" in meta["warnings"]


def test_every_run_reads_its_own_clocks(rig):
    matrix = one_run_matrix(arch=["fog", "cloud"])
    order = [condition.run_id for condition in matrix.conditions]
    marks = []
    original = rig.on_phase

    def on_phase(run_id, phase, moment):
        original(run_id, phase, moment)
        marks.append((phase, len(rig.testbed.log)))

    rig.on_phase = on_phase
    report = rig.orchestrator(matrix).run(order)
    assert set(report.statuses.values()) == {"ok"}
    reads = [index for index, command in enumerate(rig.testbed.log) if command.argv[0] == "chronyc" and command.vm == "edge1"]
    assert len(reads) == 4
    profiles = [count for phase, count in marks if phase == "profile"]
    collects = [count for phase, count in marks if phase == "collect"]
    assert reads[0] < profiles[0]
    assert collects[0] <= reads[1] < reads[2] < profiles[1]
    assert collects[1] <= reads[3]


def test_container_of_the_previous_run_is_not_reported(rig):
    rig.testbed.stale_containers.add(("cloud", "decision"))
    status, run_dir, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert meta["unexpected_containers"] == []
    assert not [warning for warning in meta["warnings"] if "containers outside the placement" in warning]
    assert not [row for row in read_csv(run_dir / "resources.csv") if row["vm"] == "cloud" and row["service"] == "decision"]


def test_container_really_running_outside_the_placement_is_still_reported(rig):
    rig.testbed.extra_containers.add(("cloud", "decision"))
    _, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert meta["unexpected_containers"] == ["cloud/decision"]
    assert "containers outside the placement: cloud/decision" in meta["warnings"]


def test_without_last_seen_series_every_container_is_kept(rig):
    rig.testbed.no_last_seen = True
    rig.testbed.stale_containers.add(("cloud", "decision"))
    _, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert meta["unexpected_containers"] == ["cloud/decision"]
