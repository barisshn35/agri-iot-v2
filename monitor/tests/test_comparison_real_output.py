import json
import os
import subprocess
from pathlib import Path

import pytest

from app.comparison import REQUIRED_CHARTS, RQS, list_outputs, load_comparison, source_csv_path

REPO = Path(__file__).resolve().parents[2]
SKIP_REASON = "the analysis venv is missing, so make_fake_data and analysis.run cannot run here. Run tools/run_tests.py analysis first or set ANALYSIS_PYTHON. analysis/tests/test_pipeline.py runs the same check with this loader"


def analysis_python() -> str | None:
    configured = os.environ.get("ANALYSIS_PYTHON")
    candidates = [Path(configured)] if configured else []
    candidates += [REPO / "analysis" / ".venv" / "Scripts" / "python.exe", REPO / "analysis" / ".venv" / "bin" / "python"]
    for candidate in candidates:
        if candidate.is_file():
            probe = subprocess.run([str(candidate), "-c", "import numpy, pandas, scipy, matplotlib"], capture_output=True)
            if probe.returncode == 0:
                return str(candidate)
    return None


@pytest.fixture(scope="module")
def real_output(tmp_path_factory) -> Path:
    python = analysis_python()
    if python is None:
        pytest.skip(SKIP_REASON)
    base = tmp_path_factory.mktemp("real_analysis")
    data, out = base / "campaign", base / "output"
    for arguments in (["analysis.make_fake_data", str(data), "--invalid", "1", "--failed", "1"], ["analysis.run", str(data), "--out", str(out), "--lang", "en", "--formats", "svg"]):
        done = subprocess.run([python, "-m", *arguments], cwd=REPO, capture_output=True, text=True, timeout=600)
        assert done.returncode == 0, done.stderr
    return out


def test_real_output_is_listed(real_output):
    assert list_outputs(real_output) == ["."]


@pytest.mark.parametrize("rq", RQS)
def test_real_output_loads_with_every_required_chart(real_output, rq):
    result = load_comparison(real_output, ".", rq)
    assert result["status"] == "ok", result["reason"]
    assert result["missing"] == []
    ids = {chart["id"] for chart in result["charts"]}
    assert set(REQUIRED_CHARTS[rq]) <= ids
    assert all(chart["source_available"] for chart in result["charts"])
    assert all(chart["has_data"] for chart in result["charts"])
    assert result["manifest"]["file"] == "manifest.json"
    for chart in result["charts"]:
        assert source_csv_path(real_output, ".", rq, chart["source_csv"]).is_file()


def test_real_summary_is_stable_json(real_output):
    for rq in RQS:
        raw = (real_output / rq / "panel_summary.json").read_text(encoding="utf-8")
        assert raw == json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def test_real_output_keeps_the_load_generator_apart_and_rq3b_on_the_decision_service(real_output):
    charts = {chart["id"]: chart for chart in load_comparison(real_output, ".", "rq3_cost_security")["charts"]}
    for identifier in ("rq3_cpu", "rq3_memory"):
        assert [series["id"] for series in charts[identifier]["series"]] == ["edge", "fog", "cloud", "load_generator"]
    keys = {column["key"] for column in charts["rq3b_compute_traffic_table"]["columns"]}
    assert {"decision_cpu_cores", "decision_memory_mb"} <= keys and not {"cpu_cores", "memory_mb"} & keys


def test_real_output_marks_both_scalability_limits(real_output):
    charts = {chart["id"]: chart for chart in load_comparison(real_output, ".", "rq1_performance")["charts"]}
    thresholds = {marker["value"]: marker["limit"] for marker in charts["rq1_scaling_p95"]["markers"] if marker["axis"] == "y"}
    assert thresholds == {500: "primary", 1000: "sensitivity"}
    keys = {column["key"] for column in charts["rq1_scaling_limits_table"]["columns"]}
    assert {"limit_devices_primary", "limit_devices_sensitivity"} <= keys
