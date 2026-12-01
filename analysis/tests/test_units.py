import json
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from analysis import config, field, make_fake_data, rq1, rq2, rq3
from analysis.config import Params
from analysis.load import DataSelectionError, load

RUN = "r"


def _scores(rows):
    return pd.DataFrame([{"msg_id": f"{RUN}.{device}.{seq}", "device_id": device, "ts": 100.0 + seq, "is_anomaly": str(flag)} for device, seq, flag in rows])


def _labels(rows):
    return pd.DataFrame([{"run_id": RUN, "device_id": device, "ts": 100.0 + seq, "seq": seq, "kind": "stuck", "field": "soil_moisture", "episode": episode} for device, seq, episode in rows],
                        columns=["run_id", "device_id", "ts", "seq", "kind", "field", "episode"])


def test_anomaly_counts_join_on_msg_id_not_on_time():
    scores = _scores([("d", 0, False), ("d", 1, True), ("d", 2, False), ("d", 3, False), ("d", 4, True), ("d", 5, True), ("d", 6, False), ("d", 7, False), ("e", 0, False), ("e", 1, False)])
    scores["ts"] = 999.0
    labels = _labels([("d", 1, 1), ("d", 2, 1), ("e", 0, 1), ("d", 50, 2)])
    counts = rq3.anomaly_counts(scores, labels, RUN, 0.0, 1000.0)
    assert (counts["tp"], counts["fp"], counts["fn"], counts["tn"]) == (1, 2, 2, 5)
    assert counts["flag_rate"] == pytest.approx(0.3)
    assert counts["prevalence"] == pytest.approx(0.3)
    assert counts["labels_unscored"] == 1
    assert (counts["episodes_scored"], counts["episode_tp"], counts["episode_fn"], counts["episode_fp"]) == (2, 1, 1, 1)
    scores_out = rq3.anomaly_scores(counts)
    assert scores_out["point_precision"] == pytest.approx(1 / 3)
    assert scores_out["point_recall"] == pytest.approx(1 / 3)
    assert scores_out["point_f1"] == pytest.approx(1 / 3)
    assert scores_out["episode_precision"] == pytest.approx(0.5)
    assert scores_out["episode_recall"] == pytest.approx(0.5)


def test_chance_baseline_follows_flag_rate():
    scores = _scores([("d", seq, seq % 5 == 0) for seq in range(100)])
    labels = _labels([("d", seq, seq // 10) for seq in range(1, 21)])
    counts = rq3.anomaly_counts(scores, labels, RUN, 0.0, 1000.0)
    result = rq3.anomaly_scores(counts)
    flag_rate, prevalence = 0.2, 0.2
    assert result["point_precision_chance"] == pytest.approx(prevalence)
    assert result["point_recall_chance"] == pytest.approx(flag_rate)
    assert result["point_f1_chance"] == pytest.approx(2 * prevalence * flag_rate / (prevalence + flag_rate))
    sizes = pd.Series([seq // 10 for seq in range(1, 21)]).value_counts().to_numpy()
    assert counts["chance_episode_tp"] == pytest.approx(float((1 - 0.8 ** sizes).sum()))
    assert counts["chance_episode_fp"] == pytest.approx(80 * 0.2 * 0.8)


def test_zero_scored_episodes_are_undefined_not_zero():
    scores = _scores([("d", 0, True), ("d", 1, False)])
    counts = rq3.anomaly_counts(scores, _labels([]), RUN, 0.0, 1000.0)
    result = rq3.anomaly_scores(counts)
    assert counts["episodes_scored"] == 0
    for name in ("point_f1", "point_recall", "episode_f1", "episode_recall", "episode_precision", "episode_f1_chance"):
        assert math.isnan(result[name]), name


def test_missed_episodes_give_f1_zero_when_defined():
    assert rq3.prf(0, 3, 2)["f1"] == 0.0
    assert rq3.prf(0, 0, 2)["f1"] == 0.0
    assert math.isnan(rq3.prf(0, 0, 2)["precision"])


def test_service_totals_leave_overhead_out():
    frame = pd.DataFrame([
        {"series": "container_cpu_cores", "vm": "edge1", "service": "decision", "value": 0.2},
        {"series": "container_cpu_cores", "vm": "edge1", "service": "decision", "value": 0.4},
        {"series": "container_cpu_cores", "vm": "edge2", "service": "decision", "value": 0.1},
        {"series": "container_memory_bytes", "vm": "edge1", "service": "decision", "value": 100.0},
        {"series": "overhead_cadvisor_cpu_cores", "vm": "edge1", "service": "cadvisor", "value": 50.0},
        {"series": "overhead_cadvisor_memory_bytes", "vm": "edge1", "service": "cadvisor", "value": 5000.0},
        {"series": "vm_cpu_pct", "vm": "edge1", "service": "", "value": 90.0},
    ])
    totals = rq3.service_totals(frame).set_index("role")
    assert totals.loc["edge", "cpu_cores"] == pytest.approx(0.4)
    assert totals.loc["edge", "memory_bytes"] == pytest.approx(100.0)
    assert len(rq3.overhead_means(frame)) == 2


def test_power_model_file_follows_the_specification():
    data = json.loads(config.POWER_MODEL_FILE.read_text(encoding="utf-8"))
    assert data["idle_w_per_vcpu"] == 3.0 and data["max_w_per_vcpu"] == 9.0
    assert data["roles_included"] == ["edge", "fog", "cloud"]
    assert "router" not in data["roles_included"] and "monitoring" not in data["roles_included"]
    model = config.load_power_model()
    assert model.watts("cloud", 0) == 12.0 and model.watts("cloud", 100) == 36.0 and model.watts("fog", 50) == 12.0


def test_energy_total_leaves_router_and_monitoring_out():
    model = config.load_power_model()
    run = load_stub()
    machines = pd.DataFrame([{"series": "vm_cpu_pct", "vm": vm, "value": 50.0} for vm in ("edge1", "edge2", "fog", "cloud", "router", "monitoring", "access")])
    row = rq3.energy_row(run, machines, model, 1000.0, {"edge1": 0.0, "edge2": 0.0}, config.load_placement_table())
    assert row["edge_w_tahmini"] == pytest.approx(0.0)
    assert row["load_generator_w_tahmini"] == pytest.approx(12.0)
    assert row["total_w_tahmini"] == pytest.approx(12.0 + 24.0)
    assert row["router_w_tahmini"] == pytest.approx(6.0)
    assert row["monitoring_w_tahmini"] == pytest.approx(12.0)


def load_stub():
    from analysis.load import Run
    return Run("r", "m", "r", {}, "ok", arch="fog", profile="good", devices=10, interval_s=5.0, window_s=3600.0)


def test_clock_rule():
    values, errors, clipped = rq1.apply_clock_rule(np.array([5.0, -0.5, -3.0]), 1.0)
    assert values.tolist() == [5.0, 0.0, -3.0]
    assert errors.tolist() == [False, False, True]
    assert clipped == 1


def test_recovery_time_is_the_end_of_replay_and_first_live_reading():
    frame = pd.DataFrame({"ts": [90.0, 95.0, 101.0, 106.0], "rx_ts": [90.1, 104.0, 105.0, 106.1]})
    assert rq2.recovery_time(frame, 100.0) == pytest.approx(5.0)
    without_replay = pd.DataFrame({"ts": [90.0, 101.0], "rx_ts": [90.1, 101.2]})
    assert rq2.recovery_time(without_replay, 100.0) == pytest.approx(1.2)
    assert math.isnan(rq2.recovery_time(pd.DataFrame({"ts": [90.0], "rx_ts": [90.1]}), 100.0))


def test_empty_cells_are_not_measurements():
    frame = pd.DataFrame({"device_id": ["n1", "n1", "n2"], "soil_moisture": [30.0, 31.0, None], "soil_temp_c": [20.0, 21.0, None], "temp_c": [None, None, 25.0], "humidity": [None, None, 50.0]})
    rows = {(device, name): values for device, name, values in field.measured_rows(frame)}
    assert ("n1", "humidity") not in rows and ("n2", "soil_moisture") not in rows and ("n1", "temp_c") not in rows
    assert {("n1", "soil_moisture"), ("n1", "soil_temp_c"), ("n2", "humidity"), ("n2", "temp_c")} <= set(rows)
    assert rows[("n1", "soil_moisture")].mean() == pytest.approx(30.5)


def test_fault_counts_per_device_and_field():
    frame = pd.DataFrame({"device_id": ["n1", "n1", "n2", "n2"], "sensor_faults": ["soil_temp_c", "soil_temp_c;soil_moisture_30", None, "lux"]})
    assert field.fault_counts(frame) == {("n1", "soil_temp_c"): 2, ("n1", "soil_moisture_30"): 1, ("n2", "lux"): 1}
    assert field.fault_counts(pd.DataFrame({"device_id": ["n1"], "sensor_faults": [float("nan")]})) == {}
    assert field.fault_counts(pd.DataFrame({"device_id": ["n1"]})) == {}


def test_sensor_table_counts_faults_and_keeps_a_field_with_only_faults():
    frame = pd.DataFrame({"run_id": ["r"] * 3, "device_id": ["n1", "n1", "n2"], "ts": [10.0, 11.0, 12.0], "soil_moisture": [30.0, 32.0, None], "soil_temp_c": [None, None, None],
                          "lux": [None, None, 5.0], "sensor_faults": ["soil_temp_c", "soil_temp_c", None]})
    run = SimpleNamespace(matrix="field-f1", window_start=0.0, window_end=100.0)
    dataset = SimpleNamespace(included=lambda name: [run] if name == "f1" else [], read=lambda *_: frame)
    table = field.sensor_summary(dataset).set_index(["device_id", "field"])
    assert list(table.columns) == ["matrix", "n", "mean", "min", "max", "faults"]
    assert table.loc[("n1", "soil_moisture"), "faults"] == 0
    assert table.loc[("n1", "soil_moisture"), "n"] == 2
    assert table.loc[("n1", "soil_temp_c"), "faults"] == 2
    assert table.loc[("n1", "soil_temp_c"), "n"] == 0
    assert math.isnan(table.loc[("n1", "soil_temp_c"), "mean"])
    assert ("n1", "lux") not in table.index


def test_sensor_table_reads_runs_from_before_the_fault_column():
    frame = pd.DataFrame({"run_id": ["r"], "device_id": ["n1"], "ts": [10.0], "soil_moisture": [30.0]})
    run = SimpleNamespace(matrix="field-f1", window_start=0.0, window_end=100.0)
    dataset = SimpleNamespace(included=lambda name: [run] if name == "f1" else [], read=lambda *_: frame)
    assert field.sensor_summary(dataset)["faults"].tolist() == [0]


def test_fake_field_readings_name_a_fault_and_leave_its_value_empty():
    rows = make_fake_data.field_readings("r", 0.0, 900.0, np.random.default_rng(1), {})
    columns = make_fake_data.FIELD_READING_COLUMNS
    faulted = [dict(zip(columns, row)) for row in rows if row[columns.index("sensor_faults")]]
    assert {row["device_id"] for row in faulted} == {"n1", "n2"}
    for row in faulted:
        assert row["sensor_faults"] == make_fake_data.FIELD_FAULT_FIELD[row["device_id"]]
        assert row[row["sensor_faults"]] == ""


def test_partly_empty_column_is_not_averaged_as_zero():
    frame = pd.DataFrame({"device_id": ["n1", "n1", "n1"], "soil_moisture": [30.0, None, 40.0]})
    rows = {(device, name): values for device, name, values in field.measured_rows(frame)}
    assert rows[("n1", "soil_moisture")].tolist() == [30.0, 40.0]


def test_pump_state_during_a_fault():
    frame = pd.DataFrame({"ts": [10.0, 110.0, 130.0], "action": ["open", "close", "open"]})
    assert field.pump_state(frame, 100.0, 200.0) == ("open", pytest.approx(10.0 + 70.0))
    assert field.pump_state(frame.iloc[:0], 100.0, 200.0) == ("close", 0.0)


def _small_dataset(path, name):
    run = path / name / "run-a"
    run.mkdir(parents=True)
    meta = {"run_id": f"{name}-a", "status": "ok", "matrix": {"name": name}, "condition": {"arch": "fog", "profile": "good", "devices": 10, "interval_s": 5, "outage_s": 0, "rep": 0},
            "window": {"start": 1.0, "end": 2.0, "seconds": 1.0}}
    (run / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def test_several_virtual_matrices_are_not_pooled(tmp_path):
    _small_dataset(tmp_path, "pilot")
    _small_dataset(tmp_path, "full")
    with pytest.raises(DataSelectionError, match="pooled"):
        load(tmp_path)
    assert [run.matrix for run in load(tmp_path, ["full"]).runs] == ["full"]
    with pytest.raises(DataSelectionError):
        load(tmp_path, ["absent"])


def test_broken_meta_and_unknown_condition_are_reported(tmp_path):
    _small_dataset(tmp_path, "full")
    broken = tmp_path / "full" / "run-b"
    broken.mkdir()
    (broken / "meta.json").write_text("{not json", encoding="utf-8")
    other = tmp_path / "full" / "run-c"
    other.mkdir()
    (other / "meta.json").write_text(json.dumps({"run_id": "c", "status": "ok", "matrix": {"name": "full"}, "condition": {"arch": "moon"}}), encoding="utf-8")
    dataset = load(tmp_path)
    codes = {issue["code"] for issue in dataset.issues}
    assert {"meta_unreadable", "bad_condition"} <= codes
    assert [run.run_id for run in dataset.runs if run.included] == ["full-a"]


def test_profile_alias_and_warnings(tmp_path):
    _small_dataset(tmp_path, "full")
    path = tmp_path / "full" / "run-a" / "meta.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["condition"]["profile"] = "bad"
    meta["profile_check"] = {"status": "fail", "detail": "x"}
    meta["clock_offset"] = {"max_abs_offset_ms": 3.0}
    path.write_text(json.dumps(meta), encoding="utf-8")
    dataset = load(tmp_path)
    assert dataset.runs[0].profile == "poor"
    assert {"profile_check_failed", "clock_offset_high"} <= {issue["code"] for issue in dataset.issues}


def test_fake_data_is_deterministic(tmp_path):
    options = make_fake_data.Options(scale="tiny")
    assert make_fake_data.latency_design("tiny")[0]["devices"] == 10
    condition = make_fake_data.outage_design("tiny")[0]
    first_dir, second_dir = tmp_path / "a", tmp_path / "b"
    first_dir.mkdir()
    second_dir.mkdir()
    make_fake_data.write_virtual_run(first_dir, condition, 0, "", options)
    make_fake_data.write_virtual_run(second_dir, condition, 0, "", options)
    names = sorted(path.name for path in next(first_dir.iterdir()).iterdir())
    assert {"meta.json", "results.csv", "anomaly.csv", "readings.csv", "outage.csv", "labels.csv", "router_counters.csv", "resources.csv", "service_metrics.csv", "mqtt_fog.jsonl.gz", "mqtt_cloud.jsonl.gz"} <= set(names)
    for name in names:
        assert (next(first_dir.iterdir()) / name).read_bytes() == (next(second_dir.iterdir()) / name).read_bytes()


def test_suppressed_p99_is_null_in_the_chart():
    table = pd.DataFrame([{"arch": "fog", "devices": 10, "interval_s": 5.0, "n": 29, "p50": 30.0, "p50_lo": 28.0, "p50_hi": 33.0, "p95": 50.0, "p95_lo": 45.0, "p95_hi": 60.0, "p99": np.nan, "p99_lo": np.nan, "p99_hi": np.nan}])
    chart = rq1._latency_chart("good", table, Params())
    points = {point["x"]: point for point in chart["series"][0]["points"]}
    assert points["p99"]["y"] is None and "low" not in points["p99"]
    assert points["p95"]["y"] == 50
    assert chart["series"][0]["label"]["en"] == "Fog (n=29)"


class _FieldDataset:
    def __init__(self, files):
        self.files = files
        self.issues = []

    def read(self, run, name, group, required=True):
        return self.files.get(name)

    def issue(self, run, severity, code, detail):
        self.issues.append((run.run_id, severity, code))


def _f2_files(fault, arch, actuator_ids, events):
    return {
        "fault.csv": pd.DataFrame({"start_ts": [100.0], "end_ts": [220.0]}),
        "actuator.csv": pd.DataFrame({"device_id": ["n1"] * len(actuator_ids), "ts": [90.0 + 10 * index for index in range(len(actuator_ids))],
                                      "msg_id": actuator_ids, "action": ["close" if name.endswith(".link_lost") else "open" for name in actuator_ids]}),
        "events.csv": pd.DataFrame({"ts": [ts for ts, _ in events], "event": [name for _, name in events]}),
        "readings.csv": pd.DataFrame({"ts": [100.0], "device_id": ["n1"], "msg_id": ["m"]}),
    }


def _f2_run(fault, arch, stimulus=True):
    meta = {"expected_readings": {"n1": 1}, "config": {"channel": "mqtt", "stimulus": {"on": True, "epoch": 1}} if stimulus else {"channel": "flash"},
            "firmware_check": {"n1_wifi_ps": "none", "n2_wifi_ps": "none"}}
    return SimpleNamespace(run_id=f"{fault}-{arch}", matrix="field-f2", fault=fault, fault_s=120, arch=arch, rep=0, meta=meta, window_start=0.0, window_end=400.0)


@pytest.mark.parametrize("fault,arch", [("hub", "edge"), ("wan", "edge"), ("wan", "fog"), ("wan", "cloud"), ("node", "edge"), ("node", "fog"), ("node", "cloud")])
def test_absent_link_lost_is_not_applicable_and_not_missing(fault, arch):
    down = field.FAULT_EVENTS[fault][0]
    dataset = _FieldDataset(_f2_files(fault, arch, ["n1.7.95.1"], [(101.0, down), (230.0, field.FAULT_EVENTS[fault][1])]))
    row = field._f2_row(dataset, _f2_run(fault, arch))
    assert row["link_lost_close"] == field.NOT_APPLICABLE
    assert row["detection_s"] == pytest.approx(1.0)
    assert row["stimulus"] is True
    assert dataset.issues == []


@pytest.mark.parametrize("arch", ["fog", "cloud"])
def test_hub_fault_in_fog_and_cloud_expects_a_link_lost_close(arch):
    closed = _FieldDataset(_f2_files("hub", arch, ["n1.7.95.1", "n1.7.101.2.link_lost"], [(100.5, "link_lost"), (230.0, "link_back")]))
    row = field._f2_row(closed, _f2_run("hub", arch))
    assert row["link_lost_close"] == "yes"
    assert row["safety_events"] == 1
    assert closed.issues == []
    missing = _FieldDataset(_f2_files("hub", arch, ["n1.7.95.1"], [(100.5, "link_lost"), (230.0, "link_back")]))
    row = field._f2_row(missing, _f2_run("hub", arch))
    assert row["link_lost_close"] == "missing"
    assert missing.issues == [(f"hub-{arch}", "warning", "no_link_lost")]


@pytest.mark.parametrize("fault,arch", [("hub", "edge"), ("wan", "cloud"), ("node", "fog")])
def test_detection_is_expected_in_every_run(fault, arch):
    dataset = _FieldDataset(_f2_files(fault, arch, ["n1.7.95.1"], [(230.0, field.FAULT_EVENTS[fault][1])]))
    row = field._f2_row(dataset, _f2_run(fault, arch))
    assert math.isnan(row["detection_s"])
    assert ("no_detection" in [code for _, _, code in dataset.issues])


def test_f2_summary_marks_link_lost_not_applicable_per_cell():
    rows = []
    for fault, arch, value in [("hub", "edge", "n/a"), ("hub", "fog", "yes"), ("hub", "fog", "missing"), ("wan", "cloud", "n/a")]:
        rows.append({"run_id": f"{fault}-{arch}-{len(rows)}", "fault": fault, "fault_s": 120, "arch": arch, "rep": len(rows), "stimulus": True, "start_ts": 0.0, "end_ts": 1.0, "decisions_during_fault": 0,
                     "safety_events": 0, "link_lost_close": value, "pump_state_at_end": "closed", "pump_open_s": 0.0, "lost_readings": 0.0, "loss_pct": 0.0, "detection_s": 1.0, "recovery_s": 1.0})
    original = field._f2_row
    try:
        field._f2_row = lambda ds, run: run
        dataset = SimpleNamespace(included=lambda name: rows if name == "f2" else [])
        _, table = field.f2_tables(dataset, Params())
    finally:
        field._f2_row = original
    cells = table.set_index(["fault", "arch"])["link_lost_close"].to_dict()
    assert cells == {("hub", "edge"): "n/a", ("hub", "fog"): "1/2", ("wan", "cloud"): "n/a"}


def test_stimulus_runs_summarise_the_real_probe():
    frame = pd.DataFrame({"run_id": ["r"] * 3, "device_id": ["n1", "n1", "n2"], "ts": [10.0, 11.0, 12.0], "soil_moisture": [20.0, 60.0, None], "stimulus": ["true", "true", None],
                          "probe_moisture": [41.0, 43.0, None], "temp_c": [None, None, 20.0]})
    run = SimpleNamespace(matrix="field-f1", window_start=0.0, window_end=100.0)
    dataset = SimpleNamespace(included=lambda name: [run] if name == "f1" else [], read=lambda *_: frame)
    table = field.sensor_summary(dataset).set_index(["device_id", "field"])
    assert table.loc[("n1", "soil_moisture"), "mean"] == pytest.approx(42.0)
    assert table.loc[("n1", "soil_moisture"), "n"] == 2
    plain = frame.drop(columns=["stimulus", "probe_moisture"])
    dataset = SimpleNamespace(included=lambda name: [run] if name == "f1" else [], read=lambda *_: plain)
    assert field.sensor_summary(dataset).set_index(["device_id", "field"]).loc[("n1", "soil_moisture"), "mean"] == pytest.approx(40.0)


def test_link_values_read_both_directions_and_tolerate_missing_parts():
    meta = {"wifi_link": {"method": "physical", "block": True, "window": {"n1": {"rssi_dbm": -80.0, "link_lost": 3}},
                          "stations": {"start": {"n1": {"signal_avg_dbm": -70.0, "tx_retries": 10.0}}, "end": {"n1": {"signal_dbm": -74.0, "tx_retries": 25.0}, "n2": None}}}}
    values = field.link_values(SimpleNamespace(meta=meta))
    assert values["method"] == "physical" and values["block"] is True
    assert values["n1_downlink_rssi_dbm"] == -80.0 and values["n1_uplink_rssi_dbm"] == pytest.approx(-72.0)
    assert values["n1_link_lost"] == 3 and values["n1_tx_retries"] == 15.0
    assert math.isnan(values["n2_uplink_rssi_dbm"]) and math.isnan(values["n2_downlink_rssi_dbm"]) and math.isnan(values["n1_tx_failed"])
    empty = field.link_values(SimpleNamespace(meta={}))
    assert empty["method"] == "" and empty["block"] is False and math.isnan(empty["n1_uplink_rssi_dbm"])


def _wifi_runs(rows):
    columns = field.F1_RUN_COLUMNS[:-2]
    return pd.DataFrame([{**dict.fromkeys(columns, np.nan), **row} for row in rows], columns=columns)


def test_rssi_not_lowered_checks_each_direction_against_the_normal_median():
    runs = _wifi_runs([
        {"run_id": "n0", "arch": "fog", "tls": False, "wifi": "normal", "block": False, "n1_downlink_rssi_dbm": -50.0, "n1_uplink_rssi_dbm": -50.0},
        {"run_id": "n1", "arch": "fog", "tls": False, "wifi": "normal", "block": False, "n1_downlink_rssi_dbm": -54.0, "n1_uplink_rssi_dbm": -52.0},
        {"run_id": "t1", "arch": "fog", "tls": True, "wifi": "normal", "block": False, "n1_downlink_rssi_dbm": -90.0, "n1_uplink_rssi_dbm": -90.0},
        {"run_id": "w0", "arch": "fog", "tls": False, "wifi": "weak", "block": True, "n1_downlink_rssi_dbm": -60.0, "n1_uplink_rssi_dbm": -56.0},
        {"run_id": "w1", "arch": "fog", "tls": False, "wifi": "weak", "block": True, "n1_downlink_rssi_dbm": -57.0, "n1_uplink_rssi_dbm": np.nan},
    ])
    dataset = _FieldDataset({})
    by_id = {run_id: SimpleNamespace(run_id=run_id) for run_id in runs["run_id"]}
    field._mark_lowered(dataset, runs, by_id)
    field._note_block(dataset, runs, by_id)
    flags = runs.set_index("run_id")
    assert flags.loc["w0", "downlink_lowered"] is True and flags.loc["w0", "uplink_lowered"] is False
    assert flags.loc["w1", "downlink_lowered"] is False and pd.isna(flags.loc["w1", "uplink_lowered"])
    assert pd.isna(flags.loc["n0", "downlink_lowered"])
    assert dataset.issues == [("w1", "warning", "rssi_not_lowered"), ("w0", "warning", "rssi_not_lowered"), ("w1", "warning", "rssi_unknown"), ("w0", "info", "weak_block")]


class _IssueSink:
    def __init__(self):
        self.issues = []

    def issue(self, run, severity, code, detail):
        self.issues.append((severity, code, detail))


@pytest.mark.parametrize("check,ok,codes", [
    ({"n1_wifi_ps": "none", "n2_wifi_ps": "none"}, True, []),
    ({"n1_wifi_ps": "min_modem", "n2_wifi_ps": "none"}, False, ["wifi_ps_not_none"]),
    ({"n1_wifi_ps": "none", "n2_wifi_ps": None}, None, ["wifi_ps_unknown"]),
    ({}, None, ["wifi_ps_unknown"]),
])
def test_first_heartbeat_power_save_is_checked(check, ok, codes):
    sink = _IssueSink()
    values = field.wifi_ps_values(sink, SimpleNamespace(meta={"firmware_check": check}))
    assert values["wifi_ps_ok"] is ok
    assert [code for _, code, _ in sink.issues] == codes
    if ok is False:
        assert sink.issues[0][0] == "warning" and "n1 min_modem" in sink.issues[0][2]


def _weak_frame(rows):
    base = {"arch": "fog", "tls": False, "rep": 0, "method": "physical", "uplink_state": "complete", "n1_uplink_rssi_dbm": -50.0}
    frame = pd.DataFrame([{**base, **row} for row in rows])
    return frame


def _verdicts(rows, metas=None):
    sink = _IssueSink()
    frame = _weak_frame(rows)
    by_id = {row["run_id"]: SimpleNamespace(run_id=row["run_id"], meta=(metas or {}).get(row["run_id"], {})) for row in rows}
    field._mark_lowered(sink, frame, by_id)
    field._mark_weakened(sink, frame, by_id)
    return frame.set_index("run_id"), sink


NORMALS = [{"run_id": f"n{rep}", "wifi": "normal", "rep": rep, "n1_downlink_rssi_dbm": -55.0, "n1_uplink_rssi_dbm": -50.0} for rep in range(3)]


def test_weakened_needs_both_directions_six_db_lower():
    frame, sink = _verdicts(NORMALS + [
        {"run_id": "both", "wifi": "weak", "n1_downlink_rssi_dbm": -70.0, "n1_uplink_rssi_dbm": -60.0},
        {"run_id": "one", "wifi": "weak", "n1_downlink_rssi_dbm": -70.0, "n1_uplink_rssi_dbm": -53.0},
    ])
    assert frame.loc["both", "weakened"] == "true"
    assert frame.loc["one", "weakened"] == "false" and frame.loc["one", "weakened_reason"] == "less than 6 dB lower in uplink"
    assert frame.loc["n0", "weakened"] == ""


def test_weakened_is_unknown_without_the_start_or_end_sample():
    frame, sink = _verdicts(NORMALS + [{"run_id": "gap", "wifi": "weak", "n1_downlink_rssi_dbm": -70.0, "n1_uplink_rssi_dbm": -60.0, "uplink_state": "incomplete"}])
    assert frame.loc["gap", "weakened"] == "unknown"
    assert "uplink: the station sample at the start or the end is missing" in frame.loc["gap", "weakened_reason"]
    assert ("warning", "weakened_unknown") in [(severity, code) for severity, code, _ in sink.issues]
    listed = field.f1_weak_check(frame.reset_index())
    assert listed["run_id"].iloc[0] == "gap" and list(listed.columns) == field.WEAK_CHECK_COLUMNS


def test_external_uses_the_downlink_only():
    frame, sink = _verdicts(NORMALS + [{"run_id": "ext", "wifi": "weak", "n1_downlink_rssi_dbm": -70.0, "n1_uplink_rssi_dbm": np.nan, "uplink_state": "unmeasured"}])
    assert frame.loc["ext", "weakened"] == "true" and frame.loc["ext", "weakened_reason"] == "6 dB or more lower in downlink"
    assert [code for _, code, _ in sink.issues] == ["uplink_unmeasured"]


def test_uplink_state_reads_the_station_samples():
    complete = {"wifi_link": {"stations": {"start": {"n1": {"signal_dbm": -60}}, "end": {"n1": {"signal_avg_dbm": -61}}}}}
    missing = {"wifi_link": {"stations": {"start": {"status": "unreachable"}, "end": {"n1": {"signal_dbm": -61}}}}}
    unmeasured = {"wifi_link": {"uplink_measured": False, "stations": {"start": None, "end": None}}}
    assert [field.uplink_state(SimpleNamespace(meta=meta)) for meta in (complete, missing, unmeasured)] == ["complete", "incomplete", "unmeasured"]


def test_outage_values_come_from_the_meta():
    meta = {"link_outages": {"n1": {"link_lost": 3, "down_total_s": 21.5, "down_max_s": 12.0, "open": 0}}}
    values = field.outage_values(SimpleNamespace(meta=meta))
    assert (values["n1_link_lost"], values["n1_down_total_s"], values["n1_down_max_s"]) == (3.0, 21.5, 12.0)
    assert np.isnan(values["n2_down_total_s"])
    assert "link_lost.ts" in field.OUTAGE_NOTE and "rx_ts" in field.OUTAGE_NOTE and "noticed" in field.OUTAGE_NOTE


class _Issues:
    def __init__(self):
        self.issues = []

    def issue(self, run, level, code, detail):
        self.issues.append((level, code, detail))


@pytest.mark.parametrize("hub,kept,codes", [
    ({"disconnects": 0, "connected_at_stop": True}, True, []),
    ({"disconnects": 2, "connected_at_stop": True}, False, ["monitoring_lost_hub"]),
    ({"disconnects": 0, "connected_at_stop": False}, False, ["monitoring_lost_hub"]),
])
def test_a_wan_fault_that_drops_the_hub_capture_is_flagged(hub, kept, codes):
    sink = _Issues()
    values = field.capture_values(sink, SimpleNamespace(meta={"brokers": {"hub": hub}}, fault="wan"))
    assert values["hub_capture_kept"] is kept and values["hub_capture_disconnects"] == hub["disconnects"]
    assert [code for _, code, _ in sink.issues] == codes


def test_hub_capture_is_only_checked_on_wan_faults():
    sink = _Issues()
    values = field.capture_values(sink, SimpleNamespace(meta={"brokers": {"hub": {"disconnects": 1, "connected_at_stop": True}}}, fault="hub"))
    assert values["hub_capture_kept"] is False and sink.issues == []
    assert field.capture_values(sink, SimpleNamespace(meta={}, fault="wan"))["hub_capture_kept"] is None
