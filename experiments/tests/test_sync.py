from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest
from conftest import one_run_matrix

from agri_exp import collect
from agri_exp.capture import raw_file, sync_topics
from agri_exp.matrix import RE_RUN_ID, MatrixError, build_matrix, load_matrix, make_run_id, summary_lines

MATRICES = Path(__file__).resolve().parents[1] / "matrices"
FULL_SHA = "1bea9dfed946eb9a0d96b9a39f581610dc9d582045c977bea3a1438d3536fb22"
FULL_PLAN = "93bd7ce09faa2ca4651a0277ce14328c4182fb28541366303a9163956c296c6f"


def plan_fingerprint(matrix):
    return hashlib.sha256("\n".join(f"{c.run_id} {c.seed}" for c in matrix.plan()).encode()).hexdigest()


def test_sync_defaults_to_false_and_suffix_only_for_sync_runs():
    matrix = one_run_matrix()
    assert matrix.conditions[0].sync is False
    assert matrix.conditions[0].factors()["sync"] is False
    assert "sy1" not in matrix.conditions[0].run_id
    synced = one_run_matrix(sync=[True])
    assert synced.conditions[0].sync is True
    assert synced.conditions[0].run_id == matrix.conditions[0].run_id.replace("-k00", "-sy1-k00")
    both = one_run_matrix(sync=[False, True])
    assert sorted(c.run_id.endswith("-sy1-k00") for c in both.conditions) == [False, True]
    base = {"arch": "edge", "profile": "rural", "devices": 100, "interval_s": 5.0, "outage_s": 600, "store_forward": False}
    assert make_run_id("outage", {**base, "sync": True}, 2) == "outage-edge-rural-n100-i5-o600-sf0-sy1-k02"
    assert make_run_id("outage", {**base, "sync": False}, 2) == "outage-edge-rural-n100-i5-o600-sf0-k02"
    with pytest.raises(MatrixError):
        one_run_matrix(sync=["yes"])


def test_full_yml_plan_and_sha_are_unchanged():
    full = load_matrix(MATRICES / "full.yml")
    assert full.sha256 == FULL_SHA
    assert plan_fingerprint(full) == FULL_PLAN
    assert len(full.conditions) == 324
    assert not any(condition.sync or "sy1" in condition.run_id for condition in full.conditions)


def test_sync_yml_has_90_paired_runs():
    sync = load_matrix(MATRICES / "sync.yml")
    full = load_matrix(MATRICES / "full.yml")
    assert len(sync.conditions) == 90
    families = {}
    for condition in sync.conditions:
        families[condition.experiment] = families.get(condition.experiment, 0) + 1
    assert families == {"latency": 54, "outage": 36}
    assert all(condition.sync and condition.arch in ("edge", "fog") for condition in sync.conditions)
    full_ids = {condition.run_id: condition for condition in full.conditions}
    for condition in sync.conditions:
        assert RE_RUN_ID.fullmatch(condition.run_id)
        twin = full_ids[condition.run_id.replace("-sy1-", "-")]
        assert twin.factors() | {"sync": True} == condition.factors()
        assert twin.timing == condition.timing
    latency = {(c.devices, c.interval_s) for c in sync.conditions if c.experiment == "latency"}
    assert latency == {(100, 5.0), (500, 5.0), (50, 1.0)}
    outage = {(c.outage_s, c.store_forward) for c in sync.conditions if c.experiment == "outage"}
    assert outage == {(o, sf) for o in (30, 120, 600) for sf in (True, False)}
    assert sync.seed == full.seed and sync.randomize
    lines = summary_lines(sync, sync.plan())
    assert "runs: 90" in lines
    assert any(line.startswith("estimated_total: ") for line in lines)
    assert [c.run_id for c in sync.plan()] == [c.run_id for c in load_matrix(MATRICES / "sync.yml").plan()]


def test_longest_sync_run_id_is_the_one_the_gateway_test_uses():
    sync = load_matrix(MATRICES / "sync.yml")
    longest = max(len(condition.run_id) for condition in sync.conditions)
    assert longest == 42
    assert "outage-edge-rural-n100-i5-o600-sf0-sy1-k02" in {c.run_id for c in sync.conditions if len(c.run_id) == longest}


def matrix_with_points(points, **factors):
    chosen = {"arch": ["fog"], "profile": ["good"], **factors}
    return build_matrix({"name": "p", "experiments": [{"name": "p", "factors": chosen, "points": points}]})


def test_points_cross_the_other_factors():
    matrix = matrix_with_points([{"devices": 10, "interval_s": 5}, {"devices": 50, "interval_s": 1}], arch=["edge", "fog"])
    assert sorted((c.arch, c.devices, c.interval_s) for c in matrix.conditions) == [
        ("edge", 10, 5.0), ("edge", 50, 1.0), ("fog", 10, 5.0), ("fog", 50, 1.0),
    ]


@pytest.mark.parametrize("points,factors,message", [
    ([], {}, "non-empty list"),
    ([{"devices": 10, "interval_s": 5}, {"devices": 20}], {}, "same factors"),
    ([{"devices": 10, "interval_s": 5}], {"devices": [10]}, "in factors and in points"),
    ([{"devices": 10, "interval_s": 5, "colour": 1}], {}, "unknown factor"),
    ([{"devices": 10, "interval_s": 5}, {"devices": 10, "interval_s": 5}], {}, "duplicate points"),
    ([{"devices": 10}], {}, "'interval_s' is required"),
])
def test_points_are_validated(points, factors, message):
    with pytest.raises(MatrixError, match=message):
        matrix_with_points(points, **factors)


def write_raw(run_dir, lines):
    run_dir.mkdir(parents=True, exist_ok=True)
    with raw_file(run_dir, "cloud").open("w", encoding="utf-8") as stream:
        for rx_ts, topic, payload in lines:
            stream.write(json.dumps({"rx_ts": rx_ts, "topic": topic, "payload": payload}) + "\n")


def test_derive_sync_writes_sync_csv_and_counts_duplicates(tmp_path):
    event = {"kind": "event", "event": "result", "sync_id": "result.r.d1.1", "msg_id": "r.d1.1", "device_id": "d1", "t_actuator": 10.5}
    summary = {"kind": "summary", "sync_id": "summary.fog.d1.0", "device_id": "d1", "window_start": 0.0, "window_end": 60.0}
    write_raw(tmp_path, [
        (11.0, "sync/event/d1", json.dumps(event)),
        (12.0, "sync/event/d1", json.dumps(event)),
        (61.0, "sync/summary/d1", json.dumps(summary)),
        (62.0, "sync/summary/d2", json.dumps(summary)),
        (63.0, "agri/results/fog", "{}"),
    ])
    stats = collect.derive_sync(tmp_path, "r")
    assert {key: stats[key] for key in ("rows", "duplicates", "invalid", "events", "summaries")} == {
        "rows": 2, "duplicates": 1, "invalid": 1, "events": 1, "summaries": 1,
    }
    assert stats["rx_ts"] == [11.0, 12.0, 61.0]
    with (tmp_path / "sync.csv").open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert list(rows[0]) == collect.SYNC_COLUMNS
    assert rows[0]["msg_id"] == "result.r.d1.1" and rows[0]["kind"] == "event" and rows[0]["ts"] == "10.5"
    assert rows[1]["kind"] == "summary" and rows[1]["window_start"] == "0.0" and rows[1]["window_end"] == "60.0"
    assert int(rows[0]["payload_bytes"]) == len(json.dumps(event).encode())


def test_derive_messages_skips_sync_topics(tmp_path):
    write_raw(tmp_path, [(11.0, "sync/event/d1", "{}"), (12.0, "other/topic", "{}")])
    raw_file(tmp_path, "fog").write_text("", encoding="utf-8")
    messages = collect.derive_messages(tmp_path, "r", "fog", False, ("fog", "cloud"))
    assert messages["rejected"] == {"bad_topic": 1}
    assert messages["foreign_run"] == 0


SETTINGS_ON = [
    {"vm": "fog", "service": "decision", "verifiable": True, "role": "producer", "upstream_sync": "on", "summary_s": "60"},
    {"vm": "fog", "service": "gateway", "verifiable": True, "role": "forwarder", "upstream_sync": "on", "summary_s": "-"},
]
WINDOW = {"start": 100.0, "end": 400.0}


def test_sync_check_passes_with_arrivals_in_every_segment_outside_the_outage():
    outage = {"down_ts": 150.0, "up_ts": 200.0}
    check = collect.check_sync(True, "fog", [120.0, 250.0], WINDOW, outage, SETTINGS_ON)
    assert check["status"] == "pass"
    assert [segment["arrivals"] for segment in check["segments"]] == [1, 1]
    assert check["segments"][0]["end"] == 150.0 and check["segments"][1]["start"] == 200.0


@pytest.mark.parametrize("arrivals,outage,problem", [
    ([], None, "between 100.000 and 400.000"),
    ([50.0, 450.0], None, "between 100.000 and 400.000"),
    ([170.0, 180.0, 250.0], {"down_ts": 150.0, "up_ts": 200.0}, "between 100.000 and 150.000"),
    ([120.0, 170.0], {"down_ts": 150.0, "up_ts": 200.0}, "between 200.000 and 400.000"),
])
def test_sync_check_fails_without_arrivals(arrivals, outage, problem):
    check = collect.check_sync(True, "edge", arrivals, WINDOW, outage, SETTINGS_ON)
    assert check["status"] == "fail"
    assert any(problem in item for item in check["problems"])


def test_sync_check_fails_when_a_service_runs_without_sync():
    settings = [dict(SETTINGS_ON[0], upstream_sync="off", role="", summary_s=None), SETTINGS_ON[1]]
    check = collect.check_sync(True, "fog", [120.0], WINDOW, None, settings)
    assert check["status"] == "fail" and "fog/decision runs with UPSTREAM_SYNC off" in check["problems"]


def test_sync_check_without_sync_warns_on_stray_messages():
    assert collect.check_sync(False, "fog", [], WINDOW, None, [])["status"] == "pass"
    check = collect.check_sync(False, "fog", [120.0], WINDOW, None, [])
    assert check["status"] == "warning" and "1 sync messages" in check["warnings"][0]
    assert collect.check_sync(True, "cloud", [], WINDOW, None, [])["status"] == "not_applicable"


def switch_commands(rig, vm):
    return [command for command in rig.testbed.log if "--wait" in command.argv and command.vm == vm]


def settings_of(command):
    return dict(command.argv[index + 1].split("=", 1) for index, value in enumerate(command.argv) if value == "--set")


def test_sync_run_in_the_edge_placement(rig):
    status, run_dir, meta = rig.run_single(one_run_matrix(arch=["edge"], sync=[True]))
    assert status == "ok", (meta["error"], meta["gaps"])
    assert meta["condition"]["sync"] is True and meta["run_id"].endswith("-sy1-k00")
    assert "fog/gateway" in meta["expected_containers"]
    assert meta["placement_check"]["status"] == "pass"
    for vm in ("fog", "cloud", *rig.env.edges):
        assert settings_of(switch_commands(rig, vm)[0])["UPSTREAM_SYNC"] == "on"
    check = meta["sync_check"]
    assert check["status"] == "pass" and check["arrivals_in_window"] > 0
    assert {(entry["vm"], entry["service"], entry["upstream_sync"]) for entry in meta["sync_settings"]} >= {
        ("fog", "gateway", "on"), ("edge1", "decision", "on"), ("edge2", "decision", "on"),
    }
    sync = meta["messages"]["sync"]
    assert sync["rows"] > 0 and sync["duplicates"] > 0
    assert (run_dir / "sync.csv").exists()


def test_run_without_sync_keeps_the_old_containers_and_sets_sync_off(rig):
    status, run_dir, meta = rig.run_single(one_run_matrix(arch=["edge"]))
    assert status == "ok"
    assert "fog/gateway" not in meta["expected_containers"]
    assert settings_of(switch_commands(rig, "fog")[0])["UPSTREAM_SYNC"] == "off"
    assert meta["sync_check"]["status"] == "pass" and meta["messages"]["sync"]["rows"] == 0


def test_sync_run_without_sync_messages_is_invalid(rig):
    rig.testbed.emit_sync = False
    status, _, meta = rig.run_single(one_run_matrix(sync=[True]))
    assert status == "invalid"
    assert "upstream sync check failed: no sync message reached the cloud" in meta["error"]


def test_sync_messages_may_stop_only_during_the_outage(rig):
    rig.testbed.sync_pause = (rig.testbed.clock.now() + 60, rig.testbed.clock.now() + 125)
    status, _, meta = rig.run_single(one_run_matrix(sync=[True], outage_s=[30]))
    assert status == "ok", meta["error"]
    assert len(meta["sync_check"]["segments"]) == 2


def test_stray_sync_messages_in_a_run_without_sync_are_a_warning(rig):
    rig.testbed.stray_sync = True
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "ok"
    assert meta["sync_check"]["status"] == "warning"
    assert any(warning.startswith("sync: ") for warning in meta["warnings"])


def test_capture_subscribes_sync_topics_on_the_cloud_broker_only():
    assert sync_topics() == {"cloud": ["sync/event/+", "sync/summary/+"]}
