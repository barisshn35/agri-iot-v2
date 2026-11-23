from __future__ import annotations

import csv
import os
import statistics
import subprocess
import sys
from pathlib import Path

import pytest

from analysis.tests.thesis_data import ARCHES, LOADS, ONSET_S, PROFILES, UNSTABLE, build_campaign

ROOT = Path(__file__).resolve().parents[2]


def run_script(name: str, *args: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "MPLBACKEND": "Agg", "PYTHONHASHSEED": "0"}
    proc = subprocess.run([sys.executable, "-m", f"analysis.thesis.{name}", *map(str, args)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, f"{name} failed\n{proc.stdout}\n{proc.stderr}"
    return proc


def read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="session")
def thesis(tmp_path_factory) -> dict[str, Path]:
    base = tmp_path_factory.mktemp("thesis")
    p = {
        "full": build_campaign(base / "data" / "full", ARCHES, True, False, 1),
        "sync": build_campaign(base / "data" / "sync", ["edge", "fog"], True, True, 2),
        "procml": build_campaign(base / "data" / "procml", ["edge", "fog"], False, False, 3),
        "out_full": base / "out_full",
        "out_sync": base / "out_sync",
        "out_procml": base / "out_procml",
        "out_thesis": base / "out_thesis",
    }
    run_script("analyze", p["full"], p["out_full"])
    run_script("stats", p["full"], p["out_full"])
    run_script("decompose", p["full"], p["out_full"])
    run_script("analyze", p["sync"], p["out_sync"])
    run_script("sync_analyze", p["sync"], p["out_sync"], p["out_full"])
    run_script("sync_figures", p["out_sync"])
    run_script("thesis_stats", p["full"], p["out_full"], p["out_thesis"])
    run_script("thesis_figures", p["out_full"], p["out_sync"], p["out_thesis"])
    run_script("analyze", p["procml"], p["out_procml"])
    run_script("decompose", p["procml"], p["out_procml"])
    return p


EXPECTED = {
    "out_full": ["runs.csv", "outage.csv", "latency_by_condition.csv", "capacity.csv",
                 "latency_stats_by_condition.csv", "latency_comparisons.csv", "outage_by_condition.csv",
                 "latency_decomposition_runs.csv", "latency_decomposition.csv"],
    "out_sync": ["runs.csv", "outage.csv", "latency_by_condition.csv", "capacity.csv",
                 "sync_latency_runs.csv", "sync_traffic_by_condition.csv", "sync_outage_runs.csv", "sync_outage_by_condition.csv"],
    "out_thesis": ["runlevel_tests.csv", "conditions.csv", "scalability_limits.csv", "clock_offsets.csv",
                   "clock_offsets_summary.csv", "server_power_estimate.csv", "anomaly_quality.csv"],
    "out_procml": ["runs.csv", "latency_by_condition.csv", "capacity.csv", "latency_decomposition_runs.csv", "latency_decomposition.csv"],
}

FIGURES = {
    "out_full": ["fig_latency_stable.png", "fig_capacity.png", "fig_anomaly_coverage.png", "fig_wan_traffic.png", "fig_outage.png"],
    "out_sync": ["fig_latency_stable.png", "fig_sync_wan.png", "fig_sync_outage.png"],
    "out_thesis": ["fig4_latency.png", "fig5_scalability.png", "fig6_outage.png", "fig7_wan.png"],
}


@pytest.mark.parametrize("out,name", [(o, n) for o, names in EXPECTED.items() for n in names])
def test_expected_csv_has_rows(thesis, out, name):
    rows = read(thesis[out] / name)
    assert rows, f"{out}/{name} is empty"


@pytest.mark.parametrize("out,name", [(o, n) for o, names in FIGURES.items() for n in names])
def test_expected_figure_written(thesis, out, name):
    path = thesis[out] / "figures" / name
    assert path.stat().st_size > 1000


def test_every_run_is_analysed(thesis):
    runs = read(thesis["out_full"] / "runs.csv")
    assert len(runs) == len(ARCHES) * (len(PROFILES) * len(LOADS) * 2 + 6)
    assert {r["status"] for r in runs} == {"ok"}


def test_latency_counts_only_results_after_model_onset(thesis):
    runs = {r["run_id"]: r for r in read(thesis["out_full"] / "runs.csv")}
    run_id = "latency-fog-rural-n100-i5-r1"
    row = runs[run_id]
    assert float(row["model_onset_s"]) == pytest.approx(ONSET_S)
    results = read(thesis["full"] / run_id / "results.csv")
    start, onset = float(row["window_start"]), float(row["latency_from_ts"])
    end = start + float(row["window_s"])
    post = [float(r["latency_ms"]) for r in results if onset <= float(r["t_sensor"]) <= end]
    pre = [float(r["latency_ms"]) for r in results if start <= float(r["t_sensor"]) < onset]
    assert int(row["results_model_active"]) == len(post)
    assert float(row["latency_p50_ms"]) == pytest.approx(statistics.median(post), abs=1e-3)
    assert float(row["latency_p50_pre_model_ms"]) == pytest.approx(statistics.median(pre), abs=1e-3)
    assert float(row["latency_p50_pre_model_ms"]) < float(row["latency_p50_ms"])


def test_overloaded_condition_is_unstable(thesis):
    arch, profile, devices, interval = UNSTABLE
    agg = read(thesis["out_full"] / "latency_by_condition.csv")
    row = next(r for r in agg if (r["arch"], r["profile"], int(r["devices"]), float(r["interval_s"])) == (arch, profile, devices, interval))
    assert row["regime"] == "unstable"
    assert int(row["reps_stable"]) == 0
    stable = [r for r in agg if r is not row]
    assert {r["regime"] for r in stable} == {"stable"}


def test_comparisons_are_run_level_with_holm(thesis):
    comps = read(thesis["out_full"] / "latency_comparisons.csv")
    assert {c["pair"] for c in comps} == {"edge-fog", "edge-cloud", "fog-cloud"}
    for c in comps:
        assert int(c["reps_a"]) == 2 and int(c["reps_b"]) == 2
        assert float(c["rep_welch_p_holm"]) >= float(c["rep_welch_p"])
    tests = read(thesis["out_thesis"] / "runlevel_tests.csv")
    assert {t["metric"] for t in tests} == {"latency_p50_ms", "latency_p95_ms"}
    assert all(0.0 < float(t["p_exact"]) <= 1.0 for t in tests)


def test_decomposition_has_both_phases(thesis):
    rows = read(thesis["out_full"] / "latency_decomposition.csv")
    for r in rows:
        assert float(r["latency_ms_increase"]) > 0


def test_outage_without_store_forward_in_cloud_has_no_actuation(thesis):
    rows = read(thesis["out_full"] / "outage.csv")
    for r in rows:
        if r["arch"] == "cloud" and r["store_forward"] == "False":
            assert float(r["longest_actuation_gap_s"]) == pytest.approx(float(r["outage_s"]))
            assert int(r["actuations_during"]) == 0


def test_sync_reduces_wan_and_store_forward_delivers(thesis):
    traffic = read(thesis["out_sync"] / "sync_traffic_by_condition.csv")
    assert all(float(r["wan_reduction_vs_cloud"]) > 0 for r in traffic)
    outage = read(thesis["out_sync"] / "sync_outage_by_condition.csv")
    for r in outage:
        frac = float(r["results_synced_frac"])
        assert frac == pytest.approx(1.0) if r["store_forward"] == "True" else frac == pytest.approx(0.0)


def test_all_thesis_scripts_present():
    names = {p.name for p in (ROOT / "analysis" / "thesis").glob("*.py")}
    assert names == {"__init__.py", "analyze.py", "stats.py", "decompose.py", "sync_analyze.py", "sync_figures.py",
                     "thesis_stats.py", "thesis_figures.py"}
