import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from analysis import config, rq1

from .conftest import run_module

P95 = "rq1_scaling_p95"
LOSS = "rq1_scaling_loss"
TABLE = "rq1_scaling_limits_table"


def write_limits(path, limits):
    path.write_text(json.dumps({"limits": limits}), encoding="utf-8")
    return path


def entry(name, p95_ms=500.0, loss_pct=1.0):
    return {"name": name, "label": {"en": name, "tr": name}, "p95_ms": p95_ms, "loss_pct": loss_pct}


def curve(p95, loss):
    count = len(p95)
    return pd.DataFrame({"arch": ["fog"] * count, "profile": ["good"] * count, "interval_s": [5.0] * count, "devices": [10, 100, 500, 1000][:count], "run_p95_ms": p95, "loss_pct": loss})


def rq1_chart(out, identifier):
    data = json.loads((out / "rq1_performance" / "panel_summary.json").read_text(encoding="utf-8"))
    return next(item for item in data["charts"] if item["id"] == identifier)


def test_committed_file_holds_primary_and_sensitivity():
    limits = config.load_scalability_limits()
    assert [(item.name, item.p95_ms, item.loss_pct) for item in limits.items] == [("primary", 500.0, 1.0), ("sensitivity", 1000.0, 1.0)]
    assert limits.file == "analysis/scalability_limits.json"
    assert not {"limit_p95_ms", "limit_loss_pct"} & set(config.Params().to_dict())


def test_known_curve_has_different_limits_under_the_two_thresholds():
    row = rq1.scaling_limits(curve([100.0, 600.0, 1200.0, 2000.0], [0.0, 0.0, 0.0, 0.0]), config.load_scalability_limits()).iloc[0]
    assert (row["limit_devices_primary"], row["limit_devices_sensitivity"]) == (100, 500)
    assert (row["limit_by_p95_primary"], row["limit_by_p95_sensitivity"]) == (100, 500)
    assert np.isnan(row["limit_by_loss_primary"]) and np.isnan(row["limit_by_loss_sensitivity"])
    assert row["criterion_sensitivity"] == "mean run p95 > 1000 ms or loss > 1 %"
    assert row["max_tested"] == 1000


def test_curve_between_the_thresholds_has_a_limit_only_under_primary():
    row = rq1.scaling_limits(curve([100.0, 600.0, 900.0], [0.0, 0.0, 0.5]), config.load_scalability_limits()).iloc[0]
    assert row["limit_devices_primary"] == 100 and row["result_primary"] == "limit"
    assert np.isnan(row["limit_devices_sensitivity"]) and row["result_sensitivity"] == "none up to max tested"


def test_loss_decides_both_limits_when_it_comes_first():
    row = rq1.scaling_limits(curve([100.0, 200.0, 600.0], [0.0, 2.0, 3.0]), config.load_scalability_limits()).iloc[0]
    assert (row["limit_devices_primary"], row["limit_devices_sensitivity"]) == (100, 100)
    assert row["limit_by_p95_primary"] == 500 and np.isnan(row["limit_by_p95_sensitivity"])


def test_limits_from_a_custom_config_change_the_table(tmp_path):
    limits = config.load_scalability_limits(write_limits(tmp_path / "other.json", [entry("primary", 50.0, 10.0), entry("strict", 20.0, 0.0)]))
    assert limits.file == "other.json"
    row = rq1.scaling_limits(curve([30.0, 60.0, 70.0], [0.0, 1.0, 2.0]), limits).iloc[0]
    assert (row["limit_devices_primary"], row["limit_devices_strict"]) == (100, 10)
    assert "limit_devices_sensitivity" not in row


@pytest.mark.parametrize(("content", "message"), [
    ("{not json", "not valid JSON"),
    ("[]", "limits must be a non-empty list"),
    (json.dumps({"limits": []}), "limits must be a non-empty list"),
    (json.dumps({"limits": ["primary"]}), "must be an object"),
    (json.dumps({"limits": [entry("sensitivity")]}), "named primary is required"),
    (json.dumps({"limits": [entry("primary"), entry("primary")]}), "unique"),
    (json.dumps({"limits": [entry("Primary Limit")]}), "name must match"),
    (json.dumps({"limits": [entry("primary", p95_ms=0)]}), "p95_ms must be above 0"),
    (json.dumps({"limits": [entry("primary", p95_ms="500")]}), "p95_ms must be a finite number"),
    (json.dumps({"limits": [entry("primary", p95_ms=True)]}), "p95_ms must be a finite number"),
    (json.dumps({"limits": [entry("primary", loss_pct=-1)]}), "loss_pct must be at least 0"),
    ('{"limits": [{"name": "primary", "label": {"en": "a", "tr": "b"}, "p95_ms": 1, "loss_pct": NaN}]}', "loss_pct must be a finite number"),
    (json.dumps({"limits": [{**entry("primary"), "p99_ms": 1}]}), "unknown keys: p99_ms"),
    (json.dumps({"limits": [{**entry("primary"), "label": {"en": "only"}}]}), "label must hold"),
])
def test_invalid_config_fails_with_a_clear_error(tmp_path, content, message):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        config.load_scalability_limits(path)


def test_invalid_config_stops_the_cli_and_keeps_the_old_output(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "out"
    (out / "rq1_performance").mkdir(parents=True)
    keep = out / "rq1_performance" / "keep.csv"
    keep.write_text("a\n", encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"limits": [entry("sensitivity")]}), encoding="utf-8")
    done = run_module("analysis.run", str(empty), "--out", str(out), "--limits", str(bad))
    assert done.returncode == 2
    assert "named primary is required" in done.stderr and "Traceback" not in done.stderr
    assert keep.is_file()
    absent = run_module("analysis.run", str(empty), "--out", str(out), "--limits", str(tmp_path / "absent.json"))
    assert absent.returncode == 2 and "Traceback" not in absent.stderr


def test_old_threshold_options_are_gone(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run_module("analysis.run", str(empty), "--limit-p95-ms", "700").returncode == 2
    params = tmp_path / "params.json"
    params.write_text(json.dumps({"limit_p95_ms": 700}), encoding="utf-8")
    done = run_module("analysis.run", str(empty), "--out", str(tmp_path / "out"), "--params", str(params))
    assert done.returncode == 2 and "unknown parameters: limit_p95_ms" in done.stderr


def test_synthetic_output_has_both_limits_side_by_side(out_dir):
    table = pd.read_csv(out_dir / "rq1_performance" / "scaling_limits.csv")
    for column in ("limit_devices_primary", "limit_devices_sensitivity", "limit_by_p95_primary", "limit_by_p95_sensitivity", "result_primary", "result_sensitivity"):
        assert column in table.columns
    assert ((table["limit_devices_primary"] != table["limit_devices_sensitivity"]) & table["limit_devices_primary"].notna()).any()
    assert (table["limit_devices_sensitivity"].dropna() >= 10).all()
    merged = table.dropna(subset=["limit_by_p95_sensitivity"])
    assert not merged.empty and (merged["limit_by_p95_primary"] <= merged["limit_by_p95_sensitivity"]).all()


def test_panel_table_shows_both_limits(out_dir):
    item = rq1_chart(out_dir, TABLE)
    assert item["kind"] == "table" and item["source_csv"] == "scaling_limits.csv"
    labels = {column["key"]: column["label"] for column in item["columns"]}
    assert labels["limit_devices_primary"]["en"] == "Limit, primary (500 ms, 1 %)"
    assert labels["limit_devices_sensitivity"]["tr"] == "Sınır, duyarlılık (1000 ms, 1 %)"
    csv_rows = pd.read_csv(out_dir / "rq1_performance" / "scaling_limits.csv")
    assert len(item["rows"]) == len(csv_rows)
    assert any(row["limit_devices_primary"] is None for row in item["rows"])


def test_charts_mark_both_thresholds_and_coinciding_ones_share_a_line(out_dir):
    p95 = rq1_chart(out_dir, P95)
    lines = {marker["value"]: marker for marker in p95["markers"] if marker["axis"] == "y"}
    assert set(lines) == {500, 1000}
    assert lines[500]["limit"] == "primary" and lines[1000]["limit"] == "sensitivity"
    assert "primary" in lines[500]["label"]["en"] and "duyarlılık" in lines[1000]["label"]["tr"]
    limits = pd.read_csv(out_dir / "rq1_performance" / "scaling_limits.csv")
    row = limits[(limits["arch"] == "cloud") & (limits["profile"] == "poor") & (limits["interval_s"] == 5)].iloc[0]
    on_series = [marker for marker in p95["markers"] if marker["axis"] == "x" and marker["series"] == "cloud.poor"]
    assert {marker["value"] for marker in on_series} == {row["limit_by_p95_primary"], row["limit_by_p95_sensitivity"]}
    assert {"primary", "sensitivity"} == {marker["limit"] for marker in on_series}
    loss = rq1_chart(out_dir, LOSS)
    shared = [marker for marker in loss["markers"] if marker["axis"] == "y"]
    assert len(shared) == 1 and shared[0]["value"] == 1 and shared[0]["limit"] == "primary"
    assert "primary" in shared[0]["label"]["en"] and "sensitivity" in shared[0]["label"]["en"]
    on_loss = [marker for marker in loss["markers"] if marker["axis"] == "x" and marker["series"] == "cloud.poor"]
    assert len(on_loss) == 1 and "sensitivity" in on_loss[0]["label"]["en"]


def test_manifest_records_the_config_as_an_input(manifest):
    recorded = manifest["scalability_limits"]
    assert recorded["file"] == "analysis/scalability_limits.json"
    raw = config.LIMITS_FILE.read_bytes().replace(b"\r\n", b"\n")
    assert recorded["sha256"] == hashlib.sha256(raw).hexdigest()
    assert [item["name"] for item in recorded["limits"]] == ["primary", "sensitivity"]
    assert "limit_p95_ms" not in manifest["params"]


def test_changing_the_config_changes_the_output(tmp_path, data_dir, out_dir):
    other = write_limits(tmp_path / "other.json", [entry("primary", 100.0, 0.5), entry("sensitivity", 4000.0, 20.0)])
    changed = tmp_path / "changed"
    done = run_module("analysis.run", str(data_dir), "--out", str(changed), "--limits", str(other), "--lang", "en", "--formats", "svg")
    assert done.returncode == 0, done.stderr
    assert (changed / "rq1_performance" / "scaling_limits.csv").read_bytes() != (out_dir / "rq1_performance" / "scaling_limits.csv").read_bytes()
    assert (changed / "rq1_performance" / "scaling.csv").read_bytes() == (out_dir / "rq1_performance" / "scaling.csv").read_bytes()
    assert {marker["value"] for marker in rq1_chart(changed, P95)["markers"] if marker["axis"] == "y"} == {100, 4000}
    manifest = json.loads((changed / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["scalability_limits"]["file"] == "other.json"
    assert manifest["scalability_limits"]["sha256"] == hashlib.sha256(other.read_bytes()).hexdigest()
