from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import fastjsonschema

RQS = ("rq1_performance", "rq2_resilience", "rq3_cost_security")
SUMMARY_FILE = "panel_summary.json"
MANIFEST_FILE = "manifest.json"
MAX_FILE_BYTES = 8 * 1024 * 1024
ROOT_OUTPUT = "."
REQUIRED_CHARTS: dict[str, tuple[str, ...]] = {
    "rq1_performance": (
        "rq1_latency_good", "rq1_latency_rural", "rq1_latency_poor",
        "rq1_scaling_p95", "rq1_scaling_loss", "rq1_scaling_limits_table",
        "rq1_kruskal_table", "rq1_dunn_table",
    ),
    "rq2_resilience": (
        "rq2_decisions_during_outage", "rq2_lost_messages", "rq2_recovery_time",
        "rq2_field_f2_table",
    ),
    "rq3_cost_security": (
        "rq3b_compute_traffic_table", "rq3b_compute_traffic_chart", "rq3_inference_time",
        "rq3_cloud_bytes_per_hour", "rq3_cpu", "rq3_memory", "rq3_server_energy_estimated",
        "rq3_field_f1_table", "rq3_anomaly_validity_table",
    ),
}
_SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_CSV_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}\.csv")
_validate = fastjsonschema.compile(
    json.loads((Path(__file__).parent / "panel_summary.schema.json").read_text(encoding="utf-8"))
)


class ComparisonError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _is_output(path: Path) -> bool:
    return (path / MANIFEST_FILE).is_file() or any((path / rq).is_dir() for rq in RQS)


def list_outputs(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    if _is_output(root):
        return [ROOT_OUTPUT]
    return sorted(child.name for child in root.iterdir()
                  if child.is_dir() and _SAFE_NAME.fullmatch(child.name) and not child.name.startswith(".")
                  and _is_output(child))


def _output_path(root: Path, output: str) -> Path:
    if output not in list_outputs(root):
        raise ComparisonError("unknown_output")
    return root if output == ROOT_OUTPUT else root / output


def _read_json(path: Path) -> Any:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("too large")
    return json.loads(path.read_bytes(), parse_constant=_reject_constant)


def _reject_constant(name: str) -> None:
    raise ValueError(name)


def manifest_summary(output_path: Path, rq: str) -> dict[str, Any] | None:
    for path in (output_path / MANIFEST_FILE, output_path / rq / MANIFEST_FILE):
        try:
            data = _read_json(path)
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict):
            continue
        fields = []
        for key in sorted(data):
            value = data[key]
            if isinstance(value, (dict, list)):
                fields.append({"key": str(key)[:64], "count": len(value)})
            elif value is None or isinstance(value, (str, int, float, bool)):
                fields.append({"key": str(key)[:64], "value": value if not isinstance(value, str) else value[:200]})
        return {"file": path.relative_to(output_path).as_posix(), "fields": fields}
    return None


def _check_ids(summary: dict[str, Any], rq: str) -> str | None:
    if summary["rq"] != rq:
        return "wrong_rq"
    ids = [chart["id"] for chart in summary["charts"]]
    if len(set(ids)) != len(ids):
        return "duplicate_chart_id"
    for chart in summary["charts"]:
        needed = ("columns", "rows") if chart["kind"] == "table" else ("x_axis", "y_axis", "series")
        if any(key not in chart for key in needed):
            return "chart_fields_missing"
    return None


def _has_data(chart: dict[str, Any]) -> bool:
    if chart["kind"] == "table":
        return bool(chart["rows"])
    return any(point["y"] is not None for series in chart["series"] for point in series["points"])


def load_comparison(root: Path, output: str, rq: str) -> dict[str, Any]:
    if rq not in RQS:
        raise ComparisonError("unknown_rq")
    output_path = _output_path(root, output)
    result: dict[str, Any] = {"output": output, "rq": rq, "status": "ok", "reason": None, "charts": [],
                              "missing": list(REQUIRED_CHARTS[rq]),
                              "manifest": manifest_summary(output_path, rq)}
    path = output_path / rq / SUMMARY_FILE
    if not path.is_file():
        result["status"] = "no_summary"
        return result
    try:
        summary = _validate(_read_json(path))
    except fastjsonschema.JsonSchemaValueException as exc:
        result.update(status="invalid", reason=exc.message[:200])
        return result
    except (OSError, ValueError, RecursionError):
        result.update(status="invalid", reason="not_json")
        return result
    problem = _check_ids(summary, rq)
    if problem:
        result.update(status="invalid", reason=problem)
        return result
    charts = []
    for chart in summary["charts"]:
        source = output_path / rq / chart["source_csv"]
        charts.append({**chart, "has_data": _has_data(chart), "source_available": source.is_file()})
    present = {chart["id"] for chart in charts}
    result["charts"] = charts
    result["missing"] = [chart_id for chart_id in REQUIRED_CHARTS[rq] if chart_id not in present]
    return result


def source_csv_path(root: Path, output: str, rq: str, name: str) -> Path:
    if rq not in RQS:
        raise ComparisonError("unknown_rq")
    if not _CSV_NAME.fullmatch(name):
        raise ComparisonError("unknown_file")
    path = _output_path(root, output) / rq / name
    if not path.is_file():
        raise ComparisonError("unknown_file")
    return path
