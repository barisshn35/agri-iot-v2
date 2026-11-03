import json
import math
from types import SimpleNamespace

import pandas as pd
import pytest

from analysis import make_fake_data, rq3
from analysis.config import PlacementTable, PowerModel, load_placement_table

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


def power_model():
    return PowerModel(3.0, 9.0, {"edge": 1, "fog": 2, "cloud": 4, "router": 1, "monitoring": 2}, ("edge", "fog", "cloud"), ("router", "monitoring"), "")


def power_row(generator, edge_pct=50.0, arch="edge"):
    machines = pd.DataFrame([
        {"series": "vm_cpu_pct", "vm": "edge1", "value": edge_pct},
        {"series": "vm_cpu_pct", "vm": "fog", "value": 0.0},
        {"series": "vm_cpu_pct", "vm": "cloud", "value": 0.0},
        {"series": "vm_cpu_pct", "vm": "router", "value": 0.0},
    ])
    run = SimpleNamespace(run_id="r", arch=arch, profile="rural", devices=100, interval_s=5, rep=1, window_s=600.0)
    return rq3.energy_row(run, machines, power_model(), 1000.0, generator, load_placement_table())


def test_vsensors_power_leaves_edge_and_the_total():
    row = power_row({"edge1": 0.1})
    assert row["load_generator_w_tahmini"] == pytest.approx(0.6)
    assert row["edge_w_tahmini"] == pytest.approx(3.0 + 3.0 - 0.6)
    assert row["total_w_tahmini"] == pytest.approx(5.4 + 6.0 + 12.0)


def test_edge_vm_keeps_its_idle_power_when_the_samples_disagree():
    row = power_row({"edge1": 0.9}, edge_pct=10.0)
    assert row["edge_w_tahmini"] == pytest.approx(3.0)
    assert row["load_generator_w_tahmini"] == pytest.approx(0.6)


def test_missing_vsensors_series_leaves_no_unseparated_value():
    row = power_row({})
    assert math.isnan(row["edge_w_tahmini"]) and math.isnan(row["load_generator_w_tahmini"]) and math.isnan(row["total_w_tahmini"])


def test_load_generator_cores_come_from_the_vsensors_series():
    frame = resources_frame(("edge1", "vsensors", 0.1, 10.0), ("edge1", "decision", 0.5, 20.0), ("edge2", "vsensors", 0.3, 10.0))
    assert rq3.load_generator_cores(frame) == {"edge1": pytest.approx(0.1), "edge2": pytest.approx(0.3)}


def test_power_tables_split_the_vm_estimate_without_losing_any(out_dir, data_dir):
    energy = csv_table(out_dir, "server_energy_runs_tahmini")
    assert (energy["load_generator_w_tahmini"] > 0).all()
    for _, row in energy.head(5).iterrows():
        run_dir = next(path.parent for path in data_dir.rglob("meta.json") if path.parent.name == row["run_id"] and "_attempts" not in path.parts)
        frame = pd.read_csv(run_dir / "resources.csv")
        cpu = frame[(frame["series"] == "vm_cpu_pct") & frame["vm"].str.startswith("edge")].groupby("vm")["value"].mean()
        assert row["edge_w_tahmini"] + row["load_generator_w_tahmini"] == pytest.approx(sum(3.0 + 6.0 * value / 100.0 for value in cpu))
    assert energy["total_w_tahmini"].to_numpy() == pytest.approx((energy["edge_w_tahmini"] + energy["fog_w_tahmini"] + energy["cloud_w_tahmini"]).to_numpy())
    assert "load_generator_w_tahmini" in csv_table(out_dir, "server_energy_tahmini").columns


def test_power_chart_shows_the_load_generator_outside_the_total(out_dir):
    chart = rq3_chart(out_dir, "rq3_server_energy_estimated")
    assert [series["id"] for series in chart["series"]] == ["total", "router", "load_generator"]
    assert "vsensors" in chart["note"]["en"] and "vsensors" in chart["note"]["tr"]


@pytest.mark.parametrize("arch", ["fog", "cloud"])
def test_whole_edge_vm_goes_to_the_load_generator_when_it_runs_only_vsensors(arch):
    row = power_row({"edge1": 0.1}, arch=arch)
    assert row["load_generator_w_tahmini"] == pytest.approx(6.0)
    assert row["edge_w_tahmini"] == 0.0
    assert row["total_w_tahmini"] == pytest.approx(6.0 + 12.0)


@pytest.mark.parametrize("arch", ["fog", "cloud"])
def test_a_load_generator_vm_needs_no_vsensors_series(arch):
    row = power_row({}, arch=arch)
    assert row["load_generator_w_tahmini"] == pytest.approx(6.0)
    assert row["edge_w_tahmini"] == 0.0
    assert row["total_w_tahmini"] == pytest.approx(6.0 + 12.0)


def test_edge_idle_power_stays_in_the_total_in_edge_placement():
    row = power_row({"edge1": 0.1}, arch="edge")
    assert row["load_generator_w_tahmini"] == pytest.approx(0.6)
    assert row["edge_w_tahmini"] == pytest.approx(5.4)
    assert row["total_w_tahmini"] == pytest.approx(5.4 + 6.0 + 12.0)


def test_every_edge_vm_goes_to_the_load_generator():
    machines = pd.DataFrame([{"series": "vm_cpu_pct", "vm": vm, "value": 50.0} for vm in ("edge1", "edge2", "fog", "cloud", "router")])
    run = SimpleNamespace(run_id="r", arch="fog", profile="rural", devices=100, interval_s=5, rep=1, window_s=600.0)
    row = rq3.energy_row(run, machines, power_model(), 1000.0, {"edge1": 0.0, "edge2": 0.0}, load_placement_table())
    assert row["load_generator_w_tahmini"] == pytest.approx(12.0)
    assert row["edge_w_tahmini"] == 0.0


def test_rule_follows_the_table_and_not_the_placement_name():
    table = PlacementTable({"fog": {"edge": frozenset({"vsensors", "gateway"})}}, "")
    machines = pd.DataFrame([{"series": "vm_cpu_pct", "vm": vm, "value": 0.0} for vm in ("edge1", "fog", "cloud", "router")])
    run = SimpleNamespace(run_id="r", arch="fog", profile="rural", devices=100, interval_s=5, rep=1, window_s=600.0)
    row = rq3.energy_row(run, machines, power_model(), 1000.0, {"edge1": 0.0}, table)
    assert row["edge_w_tahmini"] == pytest.approx(3.0)
    assert row["load_generator_w_tahmini"] == pytest.approx(0.0)


def test_placement_table_matches_the_documented_rule():
    table = load_placement_table()
    assert table.runs_architecture_service("edge", "edge")
    assert not table.runs_architecture_service("fog", "edge")
    assert not table.runs_architecture_service("cloud", "edge")
    for arch in ("edge", "fog", "cloud"):
        assert table.runs_architecture_service(arch, "fog") and table.runs_architecture_service(arch, "cloud")


def test_placement_table_agrees_with_the_fake_data():
    table = load_placement_table()
    for arch, machines in make_fake_data.PLACEMENT.items():
        for role, services in machines.items():
            assert table.services[arch][role] == frozenset(services)


def test_placement_table_needs_every_architecture(tmp_path):
    path = tmp_path / "placement.tsv"
    path.write_text("edge\tedge\tvsensors\n", encoding="utf-8")
    with pytest.raises(ValueError, match="cloud, fog"):
        load_placement_table(path)


def test_manifest_records_the_placement_table(out_dir):
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["placement"]["file"] == "infra/compose/placement.tsv"
    assert manifest["placement"]["sha256"] == load_placement_table().sha256


def test_power_tables_match_the_roles_table_by_placement(out_dir):
    energy = csv_table(out_dir, "server_energy_runs_tahmini")
    placed = energy[energy["arch"] == "edge"]
    others = energy[energy["arch"] != "edge"]
    assert not placed.empty and not others.empty
    assert (placed["edge_w_tahmini"] > 0).all()
    assert (others["edge_w_tahmini"] == 0).all()
    assert others["total_w_tahmini"].to_numpy() == pytest.approx((others["fog_w_tahmini"] + others["cloud_w_tahmini"]).to_numpy())
    roles = csv_table(out_dir, "resources_roles")
    edge_rows = roles[(roles["role"] == "edge") & (roles["arch"] != "edge")]
    assert not edge_rows.empty and (edge_rows["cpu_cores"] == 0).all()
    summary = csv_table(out_dir, "server_energy_tahmini")
    assert (summary.loc[summary["arch"] != "edge", "edge_w_tahmini"] == 0).all()
