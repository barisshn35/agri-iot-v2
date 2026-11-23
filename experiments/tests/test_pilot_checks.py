from __future__ import annotations

import csv
import shutil
import subprocess
import time

import pytest
from conftest import one_run_matrix

from agri_exp import collect
from agri_exp.remote import Commands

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


LOG_SAMPLE = """\
===========================================================================================================================================
   Date (UTC) Time     IP Address   St   Freq ppm   Skew ppm     Offset L Co  Offset sd Rem. corr. Root delay Root disp. Max. error
===========================================================================================================================================
2026-11-11 09:59:40 10.20.0.10       9     -3.541      0.075  8.400e-03 N  1  2.940e-03 -2.084e-04  1.534e-04  3.472e-05  8.304e-03
2026-11-11 10:00:12 10.20.0.10       9     -3.540      0.071  4.120e-05 N  1  3.510e-05 -2.084e-06  1.534e-04  3.472e-05  8.304e-05
2026-11-11 10:00:28 10.20.0.10       9     -3.539      0.069 -6.300e-05 N  1  2.940e-05  1.110e-06  1.534e-04  3.472e-05  8.304e-05
2026-11-11 10:00:44 10.20.0.10       9     -3.539      0.068  1.200e-05 N  1  2.700e-05  0.000e+00  1.534e-04  3.472e-05  8.304e-05
2026-11-11 10:01:30 10.20.0.10       9     -3.539      0.068  9.100e-03 N  1  2.700e-03  0.000e+00  1.534e-04  3.472e-05  8.304e-05
"""
WINDOW = (1_794_391_205.0, 1_794_391_260.0)


def test_tracking_log_keeps_only_updates_inside_the_window():
    updates = collect.parse_tracking_log(LOG_SAMPLE, *WINDOW)
    assert [update["offset_s"] for update in updates] == [4.12e-05, -6.3e-05, 1.2e-05]
    assert {update["reference"] for update in updates} == {"10.20.0.10"}
    summary = collect.tracking_summary(updates)
    assert summary == {
        "updates": 3,
        "references": ["10.20.0.10"],
        "max_abs_offset_ms": 0.063,
        "max_offset_sd_ms": 0.0351,
        "over_threshold_from": None,
        "over_threshold_to": None,
    }


def test_tracking_summary_marks_when_the_offset_was_over_the_threshold():
    updates = collect.parse_tracking_log(LOG_SAMPLE, WINDOW[0] - 30, WINDOW[1] + 40)
    summary = collect.tracking_summary(updates)
    assert summary["max_abs_offset_ms"] == pytest.approx(9.1)
    assert summary["over_threshold_from"] == WINDOW[0] - 25
    assert summary["over_threshold_to"] == WINDOW[1] + 30


def test_tracking_summary_without_updates():
    assert collect.tracking_summary([]) == {
        "updates": 0,
        "references": [],
        "max_abs_offset_ms": None,
        "max_offset_sd_ms": None,
        "over_threshold_from": None,
        "over_threshold_to": None,
    }


@pytest.mark.skipif(shutil.which("sh") is None or shutil.which("awk") is None, reason="needs sh and awk")
def test_remote_command_reads_the_rotated_and_current_log_for_the_window(rig, tmp_path):
    lines = LOG_SAMPLE.splitlines(keepends=True)
    log = tmp_path / "tracking.log"
    (tmp_path / "tracking.log.1").write_text("".join(lines[:4]), encoding="utf-8")
    log.write_text("".join(lines[:3] + lines[4:]), encoding="utf-8")
    command = Commands(rig.testbed.env).tracking_log("edge1", *WINDOW)
    assert command.argv[-2:] == ("2026-11-11 10:00:05", "2026-11-11 10:01:01")
    script = command.argv[2].replace(collect.TRACKING_LOG, log.as_posix())
    result = subprocess.run(["sh", "-c", script, "sh", *command.argv[-2:]], capture_output=True, text=True)
    assert [update["offset_s"] for update in collect.parse_tracking_log(result.stdout, *WINDOW)] == [4.12e-05, -6.3e-05, 1.2e-05]
    log.unlink()
    result = subprocess.run(["sh", "-c", script, "sh", *command.argv[-2:]], capture_output=True, text=True)
    assert collect.TRACKING_MISSING in result.stdout


@pytest.mark.parametrize(
    "arch,factors,path",
    [
        ("edge", {}, ["edge1", "edge2"]),
        ("fog", {}, ["edge1", "edge2", "fog"]),
        ("cloud", {}, ["edge1", "edge2", "cloud"]),
        ("fog", OUTAGE, ["edge1", "edge2", "fog", "router", "monitoring"]),
    ],
)
def test_window_check_reads_tracking_log_on_the_timestamp_path(rig, arch, factors, path):
    status, _, meta = rig.run_single(one_run_matrix(arch=[arch], **factors))
    assert status == "ok"
    window = meta["clock_window"]
    assert window["status"] == "pass" and window["path"] == path and window["reference"] == rig.testbed.monitoring_ip
    assert set(window["vms"]) == {"cloud", "fog", "edge1", "edge2", "router", "monitoring"}
    assert {vm for vm, entry in window["vms"].items() if entry["on_path"]} == set(path)
    edge1 = window["vms"]["edge1"]
    assert edge1["basis"] == "tracking.log" and edge1["updates"] >= 2
    assert edge1["max_abs_offset_ms"] == pytest.approx(0.041) and edge1["max_offset_sd_ms"] == pytest.approx(0.0351)
    assert edge1["references"] == [rig.testbed.monitoring_ip]
    assert edge1["sync_status_min"] == 1.0 and edge1["timex_max_abs_offset_ms"] == pytest.approx(0.03)
    monitoring = window["vms"]["monitoring"]
    assert monitoring["basis"] == "chronyc tracking"
    assert monitoring["tracking"]["start"] == monitoring["tracking"]["end"] == {"reference_id": "7F7F0101", "reference": "", "stratum": 8, "leap": "Normal"}
    assert window["reference_jump_suspected"] is False and window["vm_jump_suspected"] is None
    reads = {vm for vm, _, _ in rig.testbed.tracking_reads}
    assert reads == {"cloud", "fog", "edge1", "edge2", "router"}


def test_tracking_log_read_covers_the_measure_window(rig):
    _, _, meta = rig.run_single(one_run_matrix())
    since, until = rig.testbed.tracking_reads[0][1:]
    start, end = meta["window"]["start"], meta["window"]["end"]
    assert since == time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(start)))
    assert until == time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(int(end) + 1))


@pytest.mark.parametrize("vm,offset", [("fog", 0.0015), ("edge2", -0.0021)])
def test_tracking_offset_above_1_ms_on_the_path_makes_the_run_invalid(rig, vm, offset):
    rig.testbed.tracking_offsets[vm] = offset
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "invalid"
    assert meta["clock_window"]["status"] == "fail"
    assert f"{vm} offset up to {abs(offset) * 1000:.3f} ms" in meta["error"]
    assert "clock above 1 ms on the timestamp path during the window" in meta["error"]


def test_tracking_offset_off_the_path_is_only_a_warning(rig):
    rig.testbed.tracking_offsets["cloud"] = 0.0042
    rig.testbed.tracking_offsets["router"] = -0.0050
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert meta["clock_window"]["status"] == "pass"
    assert "clock window: cloud offset up to 4.200 ms, off the timestamp path" in meta["warnings"]
    assert "clock window: router offset up to 5.000 ms, off the timestamp path" in meta["warnings"]


def test_router_counts_only_in_outage_runs(rig):
    rig.testbed.tracking_offsets["router"] = -0.0050
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"], **OUTAGE))
    assert status == "invalid"
    assert "router offset up to 5.000 ms" in meta["error"]


def test_wrong_reference_on_the_path_makes_the_run_invalid(rig):
    rig.testbed.tracking_reference["edge1"] = "185.125.190.57"
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "invalid"
    assert f"edge1 tracked 185.125.190.57, not {rig.testbed.monitoring_ip}" in meta["error"]


def test_wrong_reference_off_the_path_is_a_warning(rig):
    rig.testbed.tracking_reference["cloud"] = "185.125.190.57"
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    assert f"clock window: cloud tracked 185.125.190.57, not {rig.testbed.monitoring_ip}, off the timestamp path" in meta["warnings"]


def test_no_tracking_update_in_the_window_on_the_path_is_incomplete(rig):
    rig.testbed.tracking_empty.add("cloud")
    status, _, meta = rig.run_single(one_run_matrix(arch=["cloud"]))
    assert status == "incomplete"
    assert meta["clock_window"]["status"] == "incomplete"
    assert meta["clock_window"]["vms"]["cloud"]["updates"] == 0
    assert {"kind": "clock_window", "detail": "cloud: no tracking.log update in the window"} in meta["gaps"]


def test_no_tracking_update_off_the_path_is_a_warning(rig):
    rig.testbed.tracking_empty.add("cloud")
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    assert "clock window: cloud: no tracking.log update in the window" in meta["warnings"]


def test_missing_tracking_log_on_the_path_is_incomplete(rig):
    rig.testbed.tracking_missing.add("edge1")
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "incomplete"
    assert {"kind": "clock_window", "detail": f"edge1: {collect.TRACKING_LOG} not readable"} in meta["gaps"]


def test_timex_offset_is_information_only(rig):
    rig.testbed.timex["fog"] = (-0.0002, 0.0150)
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert meta["clock_window"]["vms"]["fog"]["timex_max_abs_offset_ms"] == pytest.approx(15.0)
    assert not [warning for warning in meta["warnings"] if warning.startswith("clock window:")]


def test_unsynchronised_vm_on_the_path_makes_the_run_invalid(rig):
    rig.testbed.timex_unsynced.add("edge1")
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "invalid"
    assert "edge1 not synchronised (node_timex_sync_status 0)" in meta["error"]


def test_missing_sync_status_on_the_path_is_incomplete(rig):
    rig.testbed.timex_missing.add("cloud")
    status, _, meta = rig.run_single(one_run_matrix(arch=["cloud"]))
    assert status == "incomplete"
    assert {"kind": "clock_window", "detail": "cloud: no node_timex_sync_status series in the window"} in meta["gaps"]


def test_missing_sync_status_off_the_path_is_a_warning(rig):
    rig.testbed.timex_missing.add("cloud")
    status, _, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    assert "clock window: cloud: no node_timex_sync_status series in the window" in meta["warnings"]


def test_reference_sync_status_0_does_not_fail_an_outage_run(rig):
    rig.testbed.timex_unsynced.add("monitoring")
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"], **OUTAGE))
    assert status == "ok"
    window = meta["clock_window"]
    assert window["status"] == "pass" and "monitoring" in window["path"]
    assert window["vms"]["monitoring"]["sync_status_min"] == 0.0
    assert not [warning for warning in meta["warnings"] if warning.startswith("clock window:")]


def test_reference_without_sync_status_series_is_not_a_gap(rig):
    rig.testbed.timex_missing.add("monitoring")
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"], **OUTAGE))
    assert status == "ok"
    assert not [gap for gap in meta["gaps"] if gap["kind"] == "clock_window"]


@pytest.mark.parametrize(
    "tracking,problem",
    [
        ("C0A80001,192.168.0.1,3,1790000000.0,0.0,0.0,0.0,1.0,0.0,0.01,0.0,0.0,64.0,Normal\n", "reference ID C0A80001 (192.168.0.1), not 7F7F0101 (LOCL)"),
        ("7F7F0101,,10,1790000000.0,0.0,0.0,0.0,1.0,0.0,0.01,0.0,0.0,64.0,Normal\n", "stratum 10, not 8"),
        ("7F7F0101,,8,1790000000.0,0.0,0.0,0.0,1.0,0.0,0.01,0.0,0.0,64.0,Not synchronised\n", "leap Not synchronised, not Normal"),
    ],
)
def test_wrong_reference_tracking_on_the_path_makes_the_run_invalid(rig, tracking, problem):
    rig.testbed.monitoring_tracking = tracking
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"], **OUTAGE))
    assert status == "invalid"
    assert meta["clock_window"]["status"] == "fail"
    assert f"monitoring at start: {problem}" in meta["error"]
    assert f"monitoring at end: {problem}" in meta["error"]


def test_wrong_reference_tracking_off_the_path_is_a_warning(rig):
    rig.testbed.monitoring_tracking = "7F7F0101,,10,1790000000.0,0.0,0.0,0.0,1.0,0.0,0.01,0.0,0.0,64.0,Normal\n"
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert "clock window: monitoring at start: stratum 10, not 8, off the timestamp path" in meta["warnings"]


def test_same_jump_on_several_vms_points_at_the_reference(rig):
    for vm in ("edge1", "edge2", "fog", "cloud", "router"):
        rig.testbed.tracking_offsets[vm] = 0.0035
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "invalid"
    window = meta["clock_window"]
    assert window["reference_jump_suspected"] is True and window["vm_jump_suspected"] is None
    assert window["vms"]["fog"]["over_threshold_from"] == window["vms"]["fog"]["over_threshold_to"]


def test_jump_on_one_vm_names_that_vm(rig):
    rig.testbed.tracking_offsets["edge2"] = -0.0042
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "invalid"
    window = meta["clock_window"]
    assert window["reference_jump_suspected"] is False and window["vm_jump_suspected"] == "edge2"


def test_jump_suspicion_is_only_information(rig):
    rig.testbed.tracking_offsets["cloud"] = 0.0042
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert meta["clock_window"]["status"] == "pass" and meta["clock_window"]["vm_jump_suspected"] == "cloud"


@pytest.mark.parametrize(
    "intervals,expected",
    [
        ({}, {"reference_jump_suspected": False, "vm_jump_suspected": None}),
        ({"fog": (100.0, 100.0)}, {"reference_jump_suspected": False, "vm_jump_suspected": "fog"}),
        ({"fog": (100.0, 116.0), "edge1": (110.0, 140.0)}, {"reference_jump_suspected": True, "vm_jump_suspected": None}),
        ({"fog": (100.0, 100.0), "edge1": (164.0, 164.0)}, {"reference_jump_suspected": True, "vm_jump_suspected": None}),
        ({"fog": (100.0, 100.0), "edge1": (165.0, 170.0)}, {"reference_jump_suspected": False, "vm_jump_suspected": None}),
        ({"fog": (100.0, 100.0), "edge1": (100.0, 100.0), "cloud": (400.0, 400.0)}, {"reference_jump_suspected": False, "vm_jump_suspected": None}),
    ],
)
def test_jump_suspicion_from_the_over_threshold_intervals(intervals, expected):
    assert collect.jump_suspicion(intervals) == expected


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
    assert meta["missing_containers"] == []
    assert [row for row in read_csv(run_dir / "resources.csv") if row["vm"] == "cloud" and row["service"] == "decision"]


def test_container_really_running_outside_the_placement_is_still_reported(rig):
    rig.testbed.extra_containers.add(("cloud", "decision"))
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert meta["unexpected_containers"] == ["cloud/decision"]
    assert "containers outside the placement: cloud/decision" in meta["warnings"]


def test_stale_sync_containers_of_the_previous_placement_are_not_reported(rig):
    for edge in rig.env.edges:
        rig.testbed.stale_containers.update({(edge, "decision"), (edge, "gateway")})
    status, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert status == "ok"
    assert meta["unexpected_containers"] == []
    assert not [warning for warning in meta["warnings"] if "containers outside the placement" in warning]


def test_stale_and_running_foreign_containers_only_the_running_one_is_reported(rig):
    rig.testbed.stale_containers.add(("edge1", "decision"))
    rig.testbed.extra_containers.add(("cloud", "decision"))
    _, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert meta["unexpected_containers"] == ["cloud/decision"]
    assert "containers outside the placement: cloud/decision" in meta["warnings"]


def test_without_last_sample_series_every_container_is_kept(rig):
    rig.testbed.no_last_sample = True
    rig.testbed.stale_containers.add(("cloud", "decision"))
    _, _, meta = rig.run_single(one_run_matrix(arch=["fog"]))
    assert meta["unexpected_containers"] == ["cloud/decision"]
