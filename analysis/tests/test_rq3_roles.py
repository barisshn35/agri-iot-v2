import json
import math

import pandas as pd
import pytest

from analysis import make_fake_data, rq3

RQ3 = "rq3_cost_security"
REFERENCE = {"profile": "rural", "devices": 100, "interval_s": 5}


def service_row(vm, service, cores, memory):
    return [{"series": "container_cpu_cores", "vm": vm, "service": service, "value": cores}, {"series": "container_memory_bytes", "vm": vm, "service": service, "value": memory}]


def resources_frame(*rows):
    return pd.DataFrame([item for row in rows for item in service_row(*row)] + [
        {"series": "overhead_cadvisor_cpu_cores", "vm": "edge1", "service": "cadvisor", "value": 50.0},
        {"series": "vm_cpu_pct", "vm": "edge1", "service": "", "value": 90.0},
    ])


def csv_table(out_dir, name):
    return pd.read_csv(out_dir / RQ3 / f"{name}.csv")


def at_reference(frame):
    return frame[(frame["profile"] == REFERENCE["profile"]) & (frame["devices"] == REFERENCE["devices"]) & (frame["interval_s"] == REFERENCE["interval_s"])]


def rq3_chart(out_dir, identifier):
    charts = json.loads((out_dir / RQ3 / "panel_summary.json").read_text(encoding="utf-8"))["charts"]
    return next(item for item in charts if item["id"] == identifier)


def raw_means(data_dir, run_id):
    run_dir = next(path.parent for path in data_dir.rglob("meta.json") if path.parent.name == run_id and "_attempts" not in path.parts)
    frame = pd.read_csv(run_dir / "resources.csv")
    frame = frame[frame["series"].isin(["container_cpu_cores", "container_memory_bytes"])]
    return frame.groupby(["series", "vm", "service"])["value"].mean()


def test_vsensors_leaves_the_edge_role_and_becomes_its_own_row():
    frame = resources_frame(("edge1", "vsensors", 0.25, 60e6), ("edge1", "gateway", 0.5, 50e6), ("edge2", "vsensors", 0.125, 40e6), ("edge2", "decision", 1.0, 200e6), ("fog", "mosquitto", 0.75, 12e6))
    totals = rq3.service_totals(frame).set_index("role")
    assert totals.loc["edge", "cpu_cores"] == pytest.approx(1.5)
    assert totals.loc["edge", "memory_bytes"] == pytest.approx(250e6)
    assert totals.loc["load_generator", "cpu_cores"] == pytest.approx(0.375)
    assert totals.loc["load_generator", "memory_bytes"] == pytest.approx(100e6)
    assert totals.loc["fog", "cpu_cores"] == pytest.approx(0.75)


def test_edge_role_with_only_vsensors_is_zero_and_not_missing():
    totals = rq3.service_totals(resources_frame(("edge1", "vsensors", 0.25, 60e6), ("fog", "decision", 0.5, 100e6))).set_index("role")
    assert totals.loc["edge", "cpu_cores"] == 0.0 and totals.loc["edge", "memory_bytes"] == 0.0
    assert totals.loc["load_generator", "cpu_cores"] == pytest.approx(0.25)


def test_no_vsensors_series_gives_no_load_generator_row():
    assert "load_generator" not in set(rq3.service_totals(resources_frame(("fog", "decision", 0.5, 100e6)))["role"])


@pytest.mark.parametrize("arch, vm", [("fog", "fog"), ("cloud", "cloud")])
def test_decision_usage_takes_only_the_deciding_vm(arch, vm):
    frame = resources_frame(("edge1", "vsensors", 9.0, 9e9), ("fog", "gateway", 9.0, 9e9), ("cloud", "mosquitto", 9.0, 9e9), (vm, "decision", 0.5, 100e6))
    usage = rq3.decision_usage(frame, arch)
    assert usage["decision_cpu_cores"] == pytest.approx(0.5)
    assert usage["decision_memory_mb"] == pytest.approx(100.0)


def test_decision_usage_sums_the_edge_vms_in_edge_placement():
    frame = resources_frame(("edge1", "decision", 0.25, 100e6), ("edge2", "decision", 0.5, 200e6), ("edge1", "vsensors", 9.0, 9e9), ("edge1", "gateway", 9.0, 9e9))
    usage = rq3.decision_usage(frame, "edge")
    assert usage["decision_cpu_cores"] == pytest.approx(0.75)
    assert usage["decision_memory_mb"] == pytest.approx(300.0)


@pytest.mark.parametrize("stopped", [("cloud", "decision", 0.0, 0.0), ("cloud", "decision", 0.5, 150e6), ("edge1", "decision", 0.0, 0.0)])
def test_stopped_decision_on_another_vm_changes_nothing(stopped):
    active = ("fog", "decision", 0.25, 100e6)
    usage = rq3.decision_usage(resources_frame(active, stopped), "fog")
    assert usage == rq3.decision_usage(resources_frame(active), "fog")
    assert usage["decision_cpu_cores"] == pytest.approx(0.25)


def test_missing_decision_series_on_the_deciding_vm_is_empty_and_not_zero():
    usage = rq3.decision_usage(resources_frame(("fog", "gateway", 0.5, 100e6), ("cloud", "decision", 0.5, 100e6)), "fog")
    assert math.isnan(usage["decision_cpu_cores"]) and math.isnan(usage["decision_memory_mb"])


def test_generated_roles_subtract_vsensors_with_known_numbers(out_dir, data_dir):
    roles = csv_table(out_dir, "resources_roles")
    runs = at_reference(csv_table(out_dir, "compute_traffic_runs"))
    for arch, services in (("edge", ("gateway", "decision")), ("fog", ()), ("cloud", ())):
        part = at_reference(roles[roles["arch"] == arch]).set_index("role")
        generator = sum(raw_means(data_dir, run_id).loc[("container_cpu_cores", vm, "vsensors")] for run_id in runs[runs["arch"] == arch]["run_id"] for vm in make_fake_data.EDGES) / (runs["arch"] == arch).sum()
        assert part.loc["load_generator", "cpu_cores"] == pytest.approx(generator, rel=1e-6)
        expected = len(make_fake_data.EDGES) * sum(make_fake_data.SERVICE_CPU[service] * 2 for service in services)
        assert part.loc["edge", "cpu_cores"] == pytest.approx(expected, rel=0.05, abs=1e-9)
        assert part.loc["load_generator", "cpu_cores"] == pytest.approx(2 * 0.02 * 2, rel=0.05)
        assert part.loc["load_generator", "memory_mb"] == pytest.approx(2 * 60 * 1.1, rel=0.05)


def test_load_generator_is_a_series_of_both_role_charts_and_stays_apart(out_dir):
    roles = at_reference(csv_table(out_dir, "resources_roles"))
    for identifier, column in (("rq3_cpu", "cpu_cores"), ("rq3_memory", "memory_mb")):
        item = rq3_chart(out_dir, identifier)
        series = {entry["id"]: entry for entry in item["series"]}
        assert list(series) == ["edge", "fog", "cloud", "load_generator"]
        assert "Load generator" in series["load_generator"]["label"]["en"] and "Yük üreteci" in series["load_generator"]["label"]["tr"]
        assert "load generator" in item["note"]["en"] and "yük üreteci" in item["note"]["tr"]
        assert [point["y"] for point in series["edge"]["points"] if point["x"] != "edge"] == [0, 0]
        for point in series["load_generator"]["points"]:
            row = roles[(roles["arch"] == point["x"]) & (roles["role"] == "load_generator")].iloc[0]
            assert point["y"] == pytest.approx(row[column], rel=1e-6)
    assert (out_dir / RQ3 / "figures" / "rq3_cpu_en.svg").is_file()
    assert set(roles["role"]) == {"edge", "fog", "cloud", "load_generator"}
    assert list(pd.read_csv(out_dir / RQ3 / "resources_roles.csv")["role"].drop_duplicates())[-1] == "load_generator"
    assert "load_generator" in (out_dir / RQ3 / "tables" / "resources_roles.md").read_text(encoding="utf-8")


def test_generated_compute_table_holds_only_the_deciding_service(out_dir, data_dir):
    runs = csv_table(out_dir, "compute_traffic_runs")
    assert {"decision_cpu_cores", "decision_memory_mb"} <= set(runs.columns) and not {"cpu_cores", "memory_mb"} & set(runs.columns)
    assert runs["decision_cpu_cores"].notna().all() and runs["decision_memory_mb"].notna().all()
    for _, run in at_reference(runs).iterrows():
        means = raw_means(data_dir, run["run_id"])
        vms = make_fake_data.EDGES if run["arch"] == "edge" else (run["arch"],)
        cores = sum(means.loc[("container_cpu_cores", vm, "decision")] for vm in vms)
        memory = sum(means.loc[("container_memory_bytes", vm, "decision")] for vm in vms) / 1e6
        assert run["decision_cpu_cores"] == pytest.approx(cores, rel=1e-6)
        assert run["decision_memory_mb"] == pytest.approx(memory, rel=1e-6)
    main = csv_table(out_dir, "compute_traffic").set_index("arch")
    cpu, memory = make_fake_data.SERVICE_CPU["decision"] * 2, make_fake_data.SERVICE_MEMORY["decision"] * 1.1 / 1e6
    assert main.loc["edge", "decision_cpu_cores"] == pytest.approx(2 * cpu, rel=0.05)
    assert main.loc["fog", "decision_cpu_cores"] == pytest.approx(cpu, rel=0.05)
    assert main.loc["cloud", "decision_memory_mb"] == pytest.approx(memory, rel=0.05)


def test_compute_panel_entries_name_the_decision_service(out_dir):
    item = rq3_chart(out_dir, "rq3b_compute_traffic_table")
    keys = {column["key"] for column in item["columns"]}
    assert {"decision_cpu_cores", "decision_memory_mb"} <= keys and not {"cpu_cores", "memory_mb"} & keys
    assert "decision service" in item["note"]["en"] and "karar servisi" in item["note"]["tr"]
    bars = rq3_chart(out_dir, "rq3b_compute_traffic_chart")
    assert {"Decision CPU / Karar CPU", "Decision memory / Karar belleği"} <= {point["x"] for entry in bars["series"] for point in entry["points"]}
    assert "decision service only" in bars["note"]["en"]
