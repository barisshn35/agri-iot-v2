import json

import numpy as np
import pandas as pd
import pytest

from analysis import field
from analysis.config import Params
from analysis.load import load

HEADER = "ts,battery_w,battery_status,battery_pct,rapl_j,rapl_w,missing\n"


def power_csv(start, seconds, battery_w=None, rapl_w=None):
    lines = [HEADER]
    for second in range(seconds + 1):
        battery = "" if battery_w is None else f"{battery_w}"
        rapl = "" if rapl_w is None else f"{rapl_w * second}"
        lines.append(f"{start + second},{battery},Discharging,80,{rapl},,0\n")
    return "".join(lines)


def write_run(root, matrix, label, run_id, arch, watts, profile="full", source="battery", rep=0):
    folder = root / matrix / label / run_id
    folder.mkdir(parents=True)
    start = 1000.0 + rep * 2000
    meta = {"format": 1, "run_id": run_id, "status": "ok", "matrix": {"name": matrix}, "hub_label": label, "hub_profile": profile,
            "condition": {"arch": arch, "tls": False, "rep": rep, "wifi": "normal"}, "window": {"start": start + 10, "end": start + 70, "seconds": 60},
            "hub_power": {"sources": [source], "absent": {}, "samples": 100, "missing_ratio": 0.0, "battery_start_pct": 90, "battery_end_pct": 88},
            "cpu_governor": {"applied": "performance"}}
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    text = power_csv(start, 90, battery_w=watts if source == "battery" else None, rapl_w=watts if source == "rapl" else None)
    (folder / "hub_power.csv").write_text(text, encoding="utf-8")


def write_idle(root, label, watts, source="battery", stamp="20261201T000000"):
    folder = root / "_idle" / label / stamp
    folder.mkdir(parents=True)
    (folder / "idle.json").write_text(json.dumps({"kind": "hub_idle", "hub_label": label, "hub_profile": "full", "window": {"start": 0.0, "end": 600.0}}), encoding="utf-8")
    (folder / "hub_power.csv").write_text(power_csv(0.0, 600, battery_w=watts if source == "battery" else None, rapl_w=watts if source == "rapl" else None), encoding="utf-8")


def test_window_watts_for_both_sources():
    frame = pd.read_csv(pd.io.common.StringIO(power_csv(0.0, 100, battery_w=20.0, rapl_w=7.5)), dtype=str, keep_default_na=False)
    assert field.window_watts(frame, "battery", 10, 20) == (20.0, 11)
    watts, samples = field.window_watts(frame, "rapl", 10, 20)
    assert watts == pytest.approx(7.5) and samples == 11


def test_hub_power_by_label_and_arch_minus_idle(tmp_path):
    for rep, watts in enumerate((20.0, 22.0, 24.0)):
        write_run(tmp_path, "field-laptop-energy", "laptop", f"le-fog-k0{rep}", "fog", watts, rep=rep)
    write_run(tmp_path, "field-f1", "desktop", "f1-fog-tls0-k00", "fog", 40.0, source="rapl")
    write_idle(tmp_path, "laptop", 12.0)
    write_idle(tmp_path, "desktop", 30.0, source="rapl")
    ds = load(tmp_path)
    runs, table = field.hub_power_table(ds, Params())
    laptop = table[(table["hub_label"] == "laptop") & (table["arch"] == "fog")].iloc[0]
    assert laptop["n_runs"] == 3 and laptop["mean_w"] == pytest.approx(22.0) and laptop["idle_w"] == pytest.approx(12.0) and laptop["net_w"] == pytest.approx(10.0)
    assert laptop["net_w_lo"] <= 10.0 <= laptop["net_w_hi"] and laptop["source"] == "battery"
    desktop = table[table["hub_label"] == "desktop"].iloc[0]
    assert desktop["source"] == "rapl" and desktop["mean_w"] == pytest.approx(40.0) and desktop["net_w"] == pytest.approx(10.0)
    assert set(runs["governor"]) == {"performance"}


def test_laptop_runs_stay_out_of_the_main_tables(tmp_path):
    write_run(tmp_path, "field-laptop-energy", "laptop", "le-edge-k00", "edge", 20.0)
    write_run(tmp_path, "field-f1", "desktop", "f1-edge-tls0-k00", "edge", 40.0)
    ds = load(tmp_path)
    assert [run.run_id for run in ds.included("f1")] == ["f1-edge-tls0-k00"]
    variants = ds.hub_variants("f1")
    assert list(variants) == [("laptop", "full")] and [run.run_id for run in variants[("laptop", "full")]] == ["le-edge-k00"]
    assert field.variant_name("laptop", "full") == "laptop" and field.variant_name("desktop", "constrained") == "desktop_constrained"


def test_missing_idle_leaves_net_empty(tmp_path):
    write_run(tmp_path, "field-laptop-energy", "laptop", "le-cloud-k00", "cloud", 25.0)
    runs, table = field.hub_power_table(load(tmp_path), Params())
    assert np.isnan(table["idle_w"].iloc[0]) and np.isnan(table["net_w"].iloc[0]) and table["n_idle"].iloc[0] == 0


def test_block_effect_shows_battery_start_and_architecture_means(tmp_path):
    for rep, (watts, start) in enumerate(((20.0, 95), (24.0, 70), (28.0, 45))):
        for arch, extra in (("edge", 0.0), ("fog", 2.0), ("cloud", -1.0)):
            write_run(tmp_path, "field-laptop-energy", "laptop", f"le-{arch}-tls0-k0{rep}", arch, watts + extra, rep=rep)
            meta_path = tmp_path / "field-laptop-energy" / "laptop" / f"le-{arch}-tls0-k0{rep}" / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["block_index"] = rep + 1
            meta["hub_power"]["battery_start_pct"] = start - {"edge": 0, "fog": 3, "cloud": 6}[arch]
            meta["hub_power"]["battery_end_pct"] = start - {"edge": 3, "fog": 6, "cloud": 9}[arch]
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
    write_idle(tmp_path, "laptop", 12.0)
    record_path = tmp_path / "_idle" / "laptop" / "20261201T000000" / "idle.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record_path.write_text(json.dumps({**record, "block_index": 2}), encoding="utf-8")
    ds = load(tmp_path)
    runs, _ = field.hub_power_table(ds, Params())
    blocks = field.hub_power_blocks(runs, field.idle_references(ds.root))
    assert list(blocks["block_index"]) == [1, 2, 3] and list(blocks["n_runs"]) == [3, 3, 3]
    assert list(blocks["battery_start_pct"]) == [95.0, 70.0, 45.0] and list(blocks["battery_end_pct"]) == [86.0, 61.0, 36.0]
    first = blocks.iloc[0]
    assert (first["mean_w_edge"], first["mean_w_fog"], first["mean_w_cloud"]) == pytest.approx((20.0, 22.0, 19.0))
    assert np.isnan(first["block_idle_w"]) and blocks.iloc[1]["block_idle_w"] == pytest.approx(12.0)


def test_an_invalid_idle_is_left_out(tmp_path):
    write_idle(tmp_path, "laptop", 12.0)
    write_idle(tmp_path, "laptop", 30.0, stamp="20261202T000000")
    record_path = tmp_path / "_idle" / "laptop" / "20261202T000000" / "idle.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record_path.write_text(json.dumps({**record, "valid": False, "invalid_reason": "charging"}), encoding="utf-8")
    idle = field.idle_references(tmp_path)
    assert list(idle["idle_w"]) == [pytest.approx(12.0)]


def test_runs_without_blocks_give_no_block_table(tmp_path):
    write_run(tmp_path, "field-laptop-energy", "laptop", "le-fog-k00", "fog", 20.0)
    ds = load(tmp_path)
    runs, _ = field.hub_power_table(ds, Params())
    assert field.hub_power_blocks(runs, field.idle_references(ds.root)).empty
