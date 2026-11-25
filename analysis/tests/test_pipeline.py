import hashlib
import json

import fastjsonschema
import pandas as pd
import pytest

from analysis import make_fake_data

from .conftest import ROOT, run_module

RQS = ("rq1_performance", "rq2_resilience", "rq3_cost_security")
REQUIRED = {
    "rq1_performance": {"rq1_latency_good", "rq1_latency_rural", "rq1_latency_poor", "rq1_scaling_p95", "rq1_scaling_loss", "rq1_scaling_limits_table", "rq1_kruskal_table", "rq1_dunn_table"},
    "rq2_resilience": {"rq2_decisions_during_outage", "rq2_lost_messages", "rq2_recovery_time", "rq2_field_f2_table"},
    "rq3_cost_security": {"rq3b_compute_traffic_table", "rq3b_compute_traffic_chart", "rq3_cloud_bytes_per_hour", "rq3_cpu", "rq3_memory", "rq3_server_energy_estimated", "rq3_inference_time", "rq3_field_f1_table", "rq3_anomaly_validity_table"},
}
EXCLUDED_REASONS = {"status_invalid", "status_incomplete", "status_failed", "status_interrupted"}
SCHEMA = json.loads((ROOT / "monitor" / "app" / "panel_summary.schema.json").read_text(encoding="utf-8"))


def table(out_dir, rq, name):
    return pd.read_csv(out_dir / rq / f"{name}.csv")


def summary(out_dir, rq):
    return json.loads((out_dir / rq / "panel_summary.json").read_text(encoding="utf-8"))


def chart(out_dir, rq, identifier):
    return next(item for item in summary(out_dir, rq)["charts"] if item["id"] == identifier)


def all_files(root):
    return {path.relative_to(root).as_posix(): path for path in sorted(root.rglob("*")) if path.is_file()}


def test_every_byte_is_reproducible_with_another_hash_seed_and_folder(first_build, second_build):
    first, second = all_files(first_build[1]), all_files(second_build[1])
    assert first.keys() == second.keys()
    assert {name.rsplit(".", 1)[-1] for name in first} >= {"csv", "json", "png", "svg", "md", "tex"}
    different = [name for name in first if first[name].read_bytes() != second[name].read_bytes()]
    assert not different, different


def test_input_data_is_reproducible(first_build, second_build):
    first, second = all_files(first_build[0]), all_files(second_build[0])
    assert first.keys() == second.keys()
    assert not [name for name in first if first[name].read_bytes() != second[name].read_bytes()]


def test_outputs_hold_no_absolute_path_or_timestamp(first_build, manifest):
    data, out = first_build
    for path in all_files(out).values():
        if path.suffix in (".json", ".csv", ".md", ".tex", ".svg"):
            content = path.read_text(encoding="utf-8")
            for fragment in (str(data), str(out), data.as_posix(), out.as_posix(), str(ROOT), ROOT.as_posix()):
                assert fragment not in content, path
    svg = next(path for name, path in all_files(out).items() if name.endswith(".svg")).read_text(encoding="utf-8")
    assert "<dc:date>" not in svg
    assert not {"date", "timestamp", "created", "generated_at", "commit"} & set(manifest)


def test_manifest_lists_every_output_with_resolvable_inputs(first_build, manifest):
    data, out = first_build
    listed = {entry["path"] for entry in manifest["outputs"]}
    assert listed == set(all_files(out)) - {"manifest.json"}
    for rq in RQS:
        assert f"{rq}/panel_summary.json" in listed
    for entry in manifest["outputs"]:
        assert entry["input_group"] in manifest["input_groups"], entry["path"]
        assert hashlib.sha256((out / entry["path"]).read_bytes()).hexdigest() == entry["sha256"]
    for group, files in manifest["input_groups"].items():
        assert files, group
        for relative in files:
            assert (data / relative).is_file() and relative in manifest["input_files"]
    assert (out / "manifest.json").stat().st_size < 8 * 1024 * 1024
    entry = manifest["input_files"]["fake/lat-fog-good-n10-i5-sf1-k0/results.csv"]
    assert hashlib.sha256((data / "fake/lat-fog-good-n10-i5-sf1-k0/results.csv").read_bytes()).hexdigest() == entry["sha256"]


def test_excluded_runs_are_no_statistics_input(manifest):
    latency_inputs = manifest["input_groups"]["rq1_latency"]
    assert any("lat-fog-good-n10-i5-sf1-k0" in name for name in latency_inputs)
    for excluded in ("lat-edge-good-n10-i5-sf1-k2", "lat-edge-good-n100-i5-sf1-k2", "lat-edge-good-n500-i5-sf1-k2", "lat-edge-rural-n10-i5-sf1-k2", "lat-edge-rural-n100-i5-sf1-k2", "lat-edge-rural-n500-i5-sf1-k2"):
        assert not any(excluded in name for name in latency_inputs), excluded
    assert not any("_attempts" in name for files in manifest["input_groups"].values() for name in files)
    assert not any("field-" in name for name in latency_inputs)


def test_load_report_lists_reasons(out_dir):
    report = pd.read_csv(out_dir / "load_report.csv", keep_default_na=False)
    excluded = report[report["severity"] == "excluded"]
    assert EXCLUDED_REASONS == set(excluded["code"])
    assert len(excluded) == 9
    assert (excluded["detail"].str.len() > 12).all()
    missing = excluded[excluded["run_id"] == "lat-edge-rural-n10-i5-sf1-k2"].iloc[0]
    assert "missing containers" in missing["detail"] and "fog/mosquitto" in missing["detail"]
    runs = pd.read_csv(out_dir / "runs.csv")
    assert not runs.loc[runs["status"] != "ok", "included"].any()
    assert runs.loc[runs["status"] == "ok", "included"].all()


def test_poison_of_excluded_runs_and_attempts_never_reaches_statistics(out_dir):
    latency = table(out_dir, "rq1_performance", "latency_summary")
    assert latency[["p50", "p95", "p99"]].max().max() < make_fake_data.POISON_LATENCY_MS / 10
    assert table(out_dir, "rq1_performance", "latency_runs")["run_id"].str.startswith("lat-").all()


def test_summaries_validate_and_are_stable_json(out_dir):
    validate = fastjsonschema.compile(SCHEMA)
    for rq in RQS:
        raw = (out_dir / rq / "panel_summary.json").read_text(encoding="utf-8")
        data = validate(json.loads(raw))
        assert raw == json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
        assert data["rq"] == rq
        assert REQUIRED[rq] <= {item["id"] for item in data["charts"]}
        for item in data["charts"]:
            assert (out_dir / rq / item["source_csv"]).is_file(), item["id"]


def test_real_output_through_the_panel_loader(out_dir, comparison):
    assert comparison.list_outputs(out_dir) == ["."]
    for rq in RQS:
        result = comparison.load_comparison(out_dir, ".", rq)
        assert result["status"] == "ok", result["reason"]
        assert result["missing"] == []
        assert all(item["source_available"] and item["has_data"] for item in result["charts"]), rq
        assert result["manifest"]["file"] == "manifest.json"
        fields = {field["key"]: field for field in result["manifest"]["fields"]}
        assert fields["runs_included"]["value"] == 171
        assert comparison.source_csv_path(out_dir, ".", rq, result["charts"][0]["source_csv"]).is_file()


def test_every_plot_chart_has_png_and_svg_in_both_languages(out_dir):
    for rq in RQS:
        for item in summary(out_dir, rq)["charts"]:
            if item["kind"] == "table":
                continue
            for lang in ("en", "tr"):
                for suffix in ("png", "svg"):
                    assert (out_dir / rq / "figures" / f"{item['id']}_{lang}.{suffix}").stat().st_size > 1000


def test_percentiles_report_n_and_p99_is_suppressed_below_threshold(out_dir):
    latency = table(out_dir, "rq1_performance", "latency_summary")
    low = latency[latency["n"] < 100]
    high = latency[latency["n"] >= 100]
    assert not low.empty and not high.empty
    assert low["p99"].isna().all() and (low["p99_status"] == "suppressed_n_below_100").all()
    assert high["p99"].notna().all() and (high["p99_status"] == "ok").all()
    assert low["p95"].notna().all()


def test_suppressed_p99_is_null_in_the_panel_and_labels_carry_n(tmp_path, out_dir):
    item = chart(out_dir, "rq1_performance", "rq1_latency_good")
    assert all("(n=" in entry["label"]["en"] for entry in item["series"])
    assert "p99" in item["note"]["en"] and "100" in item["note"]["en"]
    assert [point["x"] for point in item["series"][0]["points"]] == ["p50", "p95", "p99"]


def test_run_level_has_one_row_per_run_with_message_count(out_dir, data_dir):
    units = table(out_dir, "rq1_performance", "latency_runs")
    assert units["run_id"].is_unique
    row = units[units["run_id"] == "lat-fog-good-n10-i5-sf1-k0"].iloc[0]
    results = pd.read_csv(data_dir / "fake" / "lat-fog-good-n10-i5-sf1-k0" / "results.csv")
    assert row["n_messages"] == len(results)
    assert row["run_p95_ms"] == pytest.approx(results["latency_ms"].quantile(0.95), rel=1e-6)
    assert {"ok", "low_n_below_20"} >= set(units["run_p95_status"])


def test_kruskal_table_has_both_levels_and_exact_p(out_dir):
    tests = table(out_dir, "rq1_performance", "kruskal")
    assert {"message", "run_p50", "run_p95"} == set(tests["level"])
    assert {"arch", "profile", "arch_profile"} == set(tests["test"])
    run_level = tests[tests["level"] != "message"]
    assert run_level["p_exact"].notna().all() and tests.loc[tests["level"] == "message", "p_exact"].isna().all()
    full = run_level[(run_level["test"] == "arch") & (run_level["p_method"] == "exact(1680)")]
    assert not full.empty
    separated = full[full["H"].round(6) == 7.2]
    assert not separated.empty and (separated["p_asymptotic"].round(3) == 0.027).all() and ((separated["p_exact"] - 6 / 1680).abs() < 1e-9).all()
    assert run_level.loc[run_level["test"] == "arch_profile", "p_method"].str.startswith("monte_carlo").all()
    assert (tests["epsilon2"].dropna() <= 1.0).all()
    dunn = table(out_dir, "rq1_performance", "dunn")
    assert (dunn["p_adj"] >= dunn["p"]).all()


def test_scaling_limit_appears_as_marker(out_dir):
    limits = table(out_dir, "rq1_performance", "scaling_limits").set_index(["arch", "profile"])
    assert limits.loc[("cloud", "poor"), "limit_by_p95_primary"] == 10
    assert limits.loc[("cloud", "poor"), "limit_by_loss_primary"] == 500
    assert pd.isna(limits.loc[("edge", "good"), "limit_devices_primary"])
    p95 = chart(out_dir, "rq1_performance", "rq1_scaling_p95")
    loss = chart(out_dir, "rq1_performance", "rq1_scaling_loss")
    assert any(marker["axis"] == "x" and marker.get("series") == "cloud.poor" and marker["value"] == 10 for marker in p95["markers"])
    assert any(marker["axis"] == "x" and marker.get("series") == "cloud.poor" and marker["value"] == 500 for marker in loss["markers"])
    assert any(marker["axis"] == "y" and marker["value"] == 500 for marker in p95["markers"])


def test_outage_shows_the_architecture_difference(out_dir):
    outage = table(out_dir, "rq2_resilience", "outage").set_index(["arch", "outage_s", "store_forward"])
    assert outage.loc[("cloud", 120, True), "decisions_during_outage"] == 0
    assert outage.loc[("fog", 120, True), "decisions_during_outage"] > 0
    assert outage.loc[("cloud", 120, False), "lost_messages"] > outage.loc[("cloud", 30, False), "lost_messages"] > 0
    assert outage.loc[("cloud", 120, True), "lost_messages"] == 0
    assert outage.loc[("cloud", 120, True), "recovery_s"] > outage.loc[("cloud", 120, False), "recovery_s"]
    assert outage.loc[("fog", 120, True), "lost_messages"] == 0


def test_dropped_scoring_is_reported_per_tier(out_dir):
    anomaly = table(out_dir, "rq3_cost_security", "anomaly_validity").set_index("arch")
    assert anomaly.loc["edge", "decision_anomaly_dropped_total"] == 74
    assert anomaly.loc["edge", "runs_with_dropped_scoring"] == 2
    assert anomaly.loc["fog", "decision_anomaly_dropped_total"] == 0
    rows = chart(out_dir, "rq3_cost_security", "rq3_anomaly_validity_table")["rows"]
    assert {row["arch"]: row["decision_anomaly_dropped_total"] for row in rows}["edge"] == 74
    assert "edge 74" in chart(out_dir, "rq3_cost_security", "rq3b_compute_traffic_table")["note"]["en"]
    report = pd.read_csv(out_dir / "load_report.csv", keep_default_na=False)
    assert (report["code"] == "anomaly_scoring_dropped").sum() == 2


def test_validity_table_has_point_episode_flag_rate_and_chance(out_dir):
    anomaly = table(out_dir, "rq3_cost_security", "anomaly_validity").set_index("arch")
    for column in ("flag_rate", "prevalence", "point_precision", "point_recall", "point_f1", "point_f1_chance", "episode_precision", "episode_recall", "episode_f1", "episode_f1_chance"):
        assert anomaly[column].notna().all(), column
    assert (anomaly["point_f1"] > anomaly["point_f1_chance"]).all()
    assert (anomaly["episode_f1"] > anomaly["episode_f1_chance"]).all()
    item = chart(out_dir, "rq3_cost_security", "rq3_anomaly_validity_table")
    assert item["kind"] == "table"
    assert "validity check" in item["title"]["en"].lower() and "not a result" in item["title"]["en"]
    assert "geçerlilik kontrolü" in item["title"]["tr"].lower() and "sonuç değil" in item["title"]["tr"]
    assert {"flag_rate", "point_precision", "point_recall", "point_f1", "point_f1_chance", "episode_precision", "episode_recall", "episode_f1", "episode_f1_chance", "runs_zero_scored_episodes"} <= {column["key"] for column in item["columns"]}
    assert (out_dir / "rq3_cost_security" / "tables" / "anomaly_validity.md").read_text(encoding="utf-8").startswith("Validity check, not a result")


def test_no_f1_chart_remains_in_the_main_presentation(out_dir):
    charts = summary(out_dir, "rq3_cost_security")["charts"]
    ids = [item["id"] for item in charts]
    assert "rq3_anomaly_f1" not in ids and "rq3_anomaly_table" not in ids
    assert ids[0] == "rq3b_compute_traffic_table" and ids[-1] == "rq3_anomaly_validity_table"
    assert not list((out_dir / "rq3_cost_security" / "figures").glob("rq3_anomaly*"))
    assert not (out_dir / "rq3_cost_security" / "anomaly.csv").exists()


def test_rq3b_main_table_holds_compute_and_traffic_per_architecture(out_dir):
    main = table(out_dir, "rq3_cost_security", "compute_traffic")
    assert list(main["arch"]) == ["edge", "fog", "cloud"]
    assert set(main["profile"]) == {"rural"} and set(main["devices"]) == {100} and set(main["interval_s"]) == {5}
    assert not [column for column in main.columns if "f1" in column or "precision" in column or "recall" in column or "flag" in column]
    runs = table(out_dir, "rq3_cost_security", "compute_traffic_runs")
    part = runs[(runs["arch"] == "cloud") & (runs["profile"] == "rural") & (runs["devices"] == 100) & (runs["interval_s"] == 5)]
    cloud = main.set_index("arch").loc["cloud"]
    assert cloud["n_runs"] == len(part) and cloud["inference_ms"] == pytest.approx(part["inference_ms"].mean(), rel=1e-6)
    assert cloud["to_cloud_mb_per_h"] == pytest.approx(part["to_cloud_mb_per_h"].mean(), rel=1e-6)
    assert cloud["decision_cpu_cores"] == pytest.approx(part["decision_cpu_cores"].mean(), rel=1e-6)
    assert cloud["decision_memory_mb"] == pytest.approx(part["decision_memory_mb"].mean(), rel=1e-6)
    traffic = table(out_dir, "rq3_cost_security", "cloud_bytes")
    same_traffic = traffic[(traffic["arch"] == "cloud") & (traffic["profile"] == "rural") & (traffic["devices"] == 100) & (traffic["interval_s"] == 5)].iloc[0]
    assert cloud["from_cloud_mb_per_h"] == pytest.approx(same_traffic["from_cloud_mb_per_h"], rel=1e-6)
    conditions = table(out_dir, "rq3_cost_security", "compute_traffic_conditions")
    assert len(conditions) > len(main)


def test_rq3b_panel_entries_and_figure(out_dir):
    item = chart(out_dir, "rq3_cost_security", "rq3b_compute_traffic_table")
    assert item["kind"] == "table" and item["source_csv"] == "compute_traffic.csv" and "f1" not in str(item["columns"]).lower()
    assert [row["arch"] for row in item["rows"]] == ["edge", "fog", "cloud"]
    assert {"inference_ms", "decision_cpu_cores", "decision_memory_mb", "to_cloud_mb_per_h", "from_cloud_mb_per_h"} <= {column["key"] for column in item["columns"]}
    bars = chart(out_dir, "rq3_cost_security", "rq3b_compute_traffic_chart")
    assert [entry["id"] for entry in bars["series"]] == ["edge", "fog", "cloud"]
    by_metric = {}
    for entry in bars["series"]:
        for point in entry["points"]:
            by_metric.setdefault(point["x"], []).append(point["y"])
    assert len(by_metric) == 4 and all(max(values) == 100 for values in by_metric.values())
    assert (out_dir / "rq3_cost_security" / "figures" / "rq3b_compute_traffic_chart_en.svg").is_file()


def test_rq3b_inputs_leave_labels_out(manifest):
    inputs = manifest["input_groups"]["rq3b_compute_traffic"]
    names = {name.rsplit("/", 1)[-1] for name in inputs}
    assert {"router_counters.csv", "resources.csv", "service_metrics.csv"} <= names
    assert not {"labels.csv", "anomaly.csv"} & names


def test_anomaly_document_is_written_and_linked():
    document = (ROOT / "docs" / "anomaly-detection.md").read_text(encoding="utf-8")
    for fragment in ("validity check", "0.718", "88.6", "289/289", "`stuck`", "`drift`", "120"):
        assert fragment in document, fragment
    assert "docs/anomaly-detection.md" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "anomaly-detection.md" in (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")


def test_zero_episode_runs_are_counted_and_undefined(out_dir):
    runs = table(out_dir, "rq3_cost_security", "anomaly_validity_runs")
    empty = runs[(runs["labels_file"] == "labels.csv") & (runs["episodes_scored"] == 0)]
    assert len(empty) == 2
    assert empty[["episode_f1", "episode_recall", "episode_precision", "point_f1"]].isna().all().all()
    anomaly = table(out_dir, "rq3_cost_security", "anomaly_validity").set_index("arch")
    assert anomaly["runs_zero_scored_episodes"].sum() == 2
    assert anomaly.loc["fog", "episode_f1_runs_defined"] == anomaly.loc["fog", "n_runs_labelled"] - anomaly.loc["fog", "runs_zero_scored_episodes"]


def test_partial_labels_give_no_accuracy(out_dir):
    runs = table(out_dir, "rq3_cost_security", "anomaly_validity_runs")
    partial = runs[runs["labels_file"] == "partial-labels.csv"]
    assert len(partial) == 1
    assert partial[["tp", "f1" if "f1" in partial else "point_f1"]].isna().all().all()
    assert partial["scored"].iloc[0] > 0


def test_inference_time_per_tier(out_dir):
    inference = table(out_dir, "rq3_cost_security", "inference").set_index("arch")
    assert inference.loc["edge", "inference_ms"] == pytest.approx(4.2, rel=0.02)
    assert inference.loc["edge", "inference_ms"] > inference.loc["fog", "inference_ms"] > inference.loc["cloud", "inference_ms"]


def test_energy_columns_are_estimates_and_total_excludes_router(out_dir):
    for name in ("server_energy_tahmini", "server_energy_runs_tahmini"):
        frame = table(out_dir, "rq3_cost_security", name)
        measures = [column for column in frame.columns if column not in ("run_id", "arch", "profile", "devices", "interval_s", "rep", "n_runs")]
        assert measures and all(column.endswith("_tahmini") for column in measures)
    energy = table(out_dir, "rq3_cost_security", "server_energy_runs_tahmini")
    assert energy["total_w_tahmini"].to_numpy() == pytest.approx((energy["edge_w_tahmini"] + energy["fog_w_tahmini"] + energy["cloud_w_tahmini"]).to_numpy())
    assert energy["router_w_tahmini"].to_numpy() == pytest.approx(1 * (3 + 6 * 0.12))
    item = chart(out_dir, "rq3_cost_security", "rq3_server_energy_estimated")
    assert item["estimated"] is True
    assert {"total", "router", "load_generator"} == {entry["id"] for entry in item["series"]}


def test_overhead_stays_out_of_service_totals(out_dir, data_dir):
    roles = table(out_dir, "rq3_cost_security", "resources_roles")
    overhead = table(out_dir, "rq3_cost_security", "resources_overhead")
    assert set(overhead["service"]) == {"cadvisor", "mosquitto-exporter"}
    row = roles[(roles["arch"] == "cloud") & (roles["profile"] == "good") & (roles["devices"] == 10) & (roles["role"] == "load_generator")].iloc[0]
    assert row["cpu_cores"] == pytest.approx(2 * 0.02 * 1.1, rel=0.05)


def test_traffic_comes_from_router_wan_b(out_dir):
    traffic = table(out_dir, "rq3_cost_security", "cloud_bytes")
    part = traffic[(traffic["profile"] == "rural") & (traffic["devices"] == 100)].set_index("arch")
    assert part.loc["cloud", "to_cloud_mb_per_h"] > 10 * part.loc["fog", "to_cloud_mb_per_h"]
    runs = table(out_dir, "rq3_cost_security", "cloud_bytes_runs")
    row = runs[runs["run_id"] == "lat-cloud-good-n10-i5-sf1-k0"].iloc[0]
    assert row["to_cloud_mb_per_h"] == pytest.approx(row["to_cloud_bytes"] / 1e6 * 6)


def test_field_f1_table(out_dir):
    f1 = table(out_dir, "rq3_cost_security", "field_f1").set_index(["arch", "tls", "wifi"])
    assert f1.loc[("edge", False, "normal"), "n_runs"] == 2
    assert f1.loc[("cloud", True, "normal"), "n1_mwh_per_h"] == pytest.approx(620, rel=0.02)
    assert f1.loc[("cloud", True, "normal"), "tls_extra_mwh_per_h"] == pytest.approx(45, rel=0.2)
    assert pd.isna(f1.loc[("cloud", False, "normal"), "tls_extra_mwh_per_h"])
    assert f1.loc[("cloud", True, "normal"), "field_exit_mb_per_h"] == pytest.approx(4 * 1.3 * 4, rel=1e-6)
    assert f1.loc[("cloud", True, "normal"), "mgmt_mb_per_h"] == pytest.approx(0.9 * 4, rel=1e-6)
    assert f1.loc[("cloud", True, "normal"), "field_exit_mb_per_h"] != f1.loc[("cloud", True, "normal"), "field_exit_mb_per_h"] + f1.loc[("cloud", True, "normal"), "mgmt_mb_per_h"]
    rows = chart(out_dir, "rq3_cost_security", "rq3_field_f1_table")["rows"]
    assert len(rows) == 9 and {row["tls"] for row in rows} == {True, False} and {row["wifi"] for row in rows} == {"normal", "weak"}


def test_field_f1_tls_extra_uses_only_normal_wifi(out_dir):
    f1 = table(out_dir, "rq3_cost_security", "field_f1").set_index(["arch", "tls", "wifi"])
    for arch in ("edge", "fog", "cloud"):
        assert f1.loc[(arch, False, "weak"), "n1_mwh_per_h"] == pytest.approx(f1.loc[(arch, False, "normal"), "n1_mwh_per_h"] + 30, rel=0.01)
        assert pd.isna(f1.loc[(arch, False, "weak"), "tls_extra_mwh_per_h"])
        expected = f1.loc[(arch, True, "normal"), "n1_mwh_per_h"] - f1.loc[(arch, False, "normal"), "n1_mwh_per_h"]
        assert f1.loc[(arch, True, "normal"), "tls_extra_mwh_per_h"] == pytest.approx(expected, rel=1e-6)


def test_field_f1_weak_against_normal_wifi(out_dir):
    wifi = table(out_dir, "rq3_cost_security", "field_f1_wifi").set_index(["arch", "metric"])
    assert set(wifi.index.get_level_values("arch")) == {"edge", "fog", "cloud"}
    assert wifi.loc[("edge", "n1_downlink_rssi_dbm"), "weak_minus_normal"] == pytest.approx(-23, abs=1.5)
    assert abs(wifi.loc[("edge", "n1_uplink_rssi_dbm"), "weak_minus_normal"]) < 2
    assert wifi.loc[("fog", "n1_mwh_per_h"), "weak_minus_normal"] == pytest.approx(30, rel=0.05)
    assert wifi.loc[("cloud", "latency_p50_ms"), "weak_minus_normal"] > 0
    assert wifi.loc[("fog", "n1_link_lost"), "weak"] == 2 and wifi.loc[("fog", "n1_link_lost"), "normal"] == 0
    assert (wifi.loc[("edge", "n1_mwh_per_h"), "n_normal"], wifi.loc[("edge", "n1_mwh_per_h"), "n_weak"]) == (2, 3)
    assert wifi.loc[("edge", "n1_mwh_per_h"), "p_method"] == "exact(10)" and wifi.loc[("fog", "n1_mwh_per_h"), "p_method"] == "exact(20)"
    assert wifi.loc[("fog", "n1_mwh_per_h"), "p_exact"] == pytest.approx(0.1) and wifi.loc[("fog", "n1_mwh_per_h"), "effect"] == "large"


def test_field_f1_rssi_not_lowered_is_judged_per_direction(out_dir):
    report = pd.read_csv(out_dir / "load_report.csv")
    flagged = report[report["code"] == "rssi_not_lowered"]
    assert len(flagged) == 9 and flagged["detail"].str.startswith("uplink:").all()
    runs = table(out_dir, "rq3_cost_security", "field_f1_runs")
    weak = runs[runs["wifi"] == "weak"]
    assert weak["downlink_lowered"].astype(bool).all() and not weak["uplink_lowered"].astype(bool).any()
    assert runs[runs["wifi"] == "normal"]["downlink_lowered"].isna().all()
    assert set(weak["method"]) == {"txpower"} and not weak["block"].astype(bool).any()


def test_field_f2_table(out_dir):
    f2 = table(out_dir, "rq2_resilience", "field_f2").set_index(["fault", "fault_s", "arch"])
    assert f2.loc[("hub", 120, "edge"), "n_runs"] == 2
    assert f2.loc[("wan", 120, "edge"), "decisions_during_fault"] == 2
    assert f2.loc[("wan", 120, "cloud"), "safety_events"] == 1
    assert f2.loc[("wan", 120, "cloud"), "decisions_during_fault"] == 0
    assert f2.loc[("wan", 600, "cloud"), "lost_readings"] > f2.loc[("wan", 120, "cloud"), "lost_readings"] > 0
    assert 0 < f2.loc[("node", 120, "fog"), "detection_s"] < 30
    assert 0 < f2.loc[("node", 120, "fog"), "recovery_s"] < 25
    assert f2.loc[("node", 120, "fog"), "lost_readings"] == pytest.approx(13, abs=1)
    assert len(chart(out_dir, "rq2_resilience", "rq2_field_f2_table")["rows"]) == len(f2)


def test_unmeasured_fields_never_appear_in_field_values(out_dir, data_dir):
    sensors = table(out_dir, "rq3_cost_security", "field_sensors")
    pairs = set(zip(sensors["device_id"], sensors["field"]))
    assert ("n1", "humidity") not in pairs and ("n2", "soil_moisture") not in pairs and ("n1", "temp_c") not in pairs
    assert ("n2", "humidity") in pairs and ("n1", "soil_moisture") in pairs
    assert (sensors.loc[sensors["field"] == "humidity", "min"] > 0).all()
    assert (sensors.loc[sensors["field"] == "soil_moisture", "max"] < 100).all()
    readings = pd.read_csv(data_dir / "field-f1" / "f1-edge-tls0-k0" / "readings.csv")
    n1 = readings[readings["device_id"] == "n1"]
    n2 = readings[readings["device_id"] == "n2"]
    assert n1["humidity"].isna().all() and n1["temp_c"].isna().all() and n1["soil_temp_c"].notna().all()
    assert n2["soil_moisture"].isna().all() and n2["soil_moisture_30"].isna().all() and n2["humidity"].notna().all()
    means = sensors[sensors["matrix"] == sensors["matrix"].iloc[0]].set_index(["device_id", "field"])["mean"]
    assert means[("n1", "soil_moisture")] > 30 and means[("n2", "temp_c")] > 20


def test_fake_data_writes_every_documented_file_and_defect(data_dir):
    run = data_dir / "fake" / "lat-fog-good-n10-i5-sf1-k0"
    assert {"meta.json", "results.csv", "anomaly.csv", "labels.csv", "router_counters.csv", "resources.csv", "service_metrics.csv", "mqtt_fog.jsonl.gz", "mqtt_cloud.jsonl.gz"} == {path.name for path in run.iterdir()}
    assert {"campaign.json", "state.json", "index.csv"} <= {path.name for path in (data_dir / "fake").iterdir()}
    assert (data_dir / "fake" / "_attempts").is_dir()
    assert (data_dir / "fake" / "lat-edge-poor-n500-i5-sf1-k2" / "partial-labels.csv").is_file()
    failed = data_dir / "fake" / "lat-edge-rural-n100-i5-sf1-k2"
    assert {path.name for path in failed.iterdir()} == {"meta.json", "mqtt_fog.jsonl"}
    missing = pd.read_csv(data_dir / "fake" / "lat-edge-rural-n10-i5-sf1-k2" / "resources.csv", keep_default_na=False)
    assert missing[(missing["vm"] == "fog") & (missing["service"] == "mosquitto")].empty
    meta = json.loads((data_dir / "fake" / "lat-edge-rural-n10-i5-sf1-k2" / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "incomplete" and meta["missing_containers"]
    assert meta["gaps"][0]["kind"] == "container_series"
    for name in ("power.csv", "traffic.csv", "readings.csv", "results.csv", "meta.json"):
        assert (data_dir / "field-f1" / "f1-edge-tls0-k0" / name).is_file()
    for name in ("fault.csv", "actuator.csv", "events.csv", "readings.csv", "meta.json"):
        assert (data_dir / "field-f2" / "f2-wan-edge-f120-k0" / name).is_file()


def test_cli_codes_and_empty_data_are_honest(tmp_path, comparison):
    assert run_module("analysis.run", str(tmp_path / "absent")).returncode == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "empty_out"
    result = run_module("analysis.run", str(empty), "--out", str(out))
    assert result.returncode == 1, result.stderr
    for rq in RQS:
        loaded = comparison.load_comparison(out, ".", rq)
        assert loaded["status"] == "ok", loaded["reason"]
        assert loaded["missing"] == []
        assert not any(item["has_data"] for item in loaded["charts"])
    assert not list(out.rglob("*.png"))


def test_rerun_replaces_old_output(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "out"
    (out / "rq1_performance").mkdir(parents=True)
    (out / "rq1_performance" / "stale.csv").write_text("a\n", encoding="utf-8")
    run_module("analysis.run", str(empty), "--out", str(out))
    assert not (out / "rq1_performance" / "stale.csv").exists()
