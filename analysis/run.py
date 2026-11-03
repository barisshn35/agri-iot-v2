from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__, panel, plots, rq1, rq2, rq3
from .config import DEFAULT_OUT, LIMITS_FILE, PACKAGE_DIR, POWER_MODEL_FILE, RQ1, RQ2, RQ3, RQS, RUN_STATUSES, Params, ScalabilityLimits, load_placement_table, load_power_model, load_scalability_limits, update_params
from .load import DataSelectionError, Dataset, load
from .output import Output, dumps_stable

LOAD_GROUP = "load"
CHART_GROUPS = {
    "rq1_": rq1.GROUP,
    "rq2_field": "field_f2",
    "rq2_": rq2.GROUP,
    "rq3b_": rq3.GROUP_COMPUTE,
    "rq3_cloud": rq3.GROUP_TRAFFIC,
    "rq3_cpu": rq3.GROUP_RESOURCES,
    "rq3_memory": rq3.GROUP_RESOURCES,
    "rq3_server": rq3.GROUP_RESOURCES,
    "rq3_anomaly": rq3.GROUP_ANOMALY,
    "rq3_inference": rq3.GROUP_INFERENCE,
    "rq3_field": "field_f1",
}
SUMMARY_GROUPS = {RQ1: (rq1.GROUP,), RQ2: (rq2.GROUP, "field_f2"), RQ3: (rq3.GROUP_TRAFFIC, rq3.GROUP_RESOURCES, rq3.GROUP_ANOMALY, rq3.GROUP_INFERENCE, "field_f1")}
PACKAGES = ("numpy", "pandas", "scipy", "matplotlib")


def code_sha256() -> str:
    digest = hashlib.sha256()
    for path in sorted(PACKAGE_DIR.glob("*.py")) + [POWER_MODEL_FILE, LIMITS_FILE]:
        digest.update(path.name.encode())
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def versions() -> dict[str, str]:
    result = {"python": sys.version.split()[0]}
    for package in PACKAGES:
        result[package] = importlib.metadata.version(package)
    return result


def chart_group(chart_id: str) -> str:
    for prefix, group in CHART_GROUPS.items():
        if chart_id.startswith(prefix):
            return group
    raise KeyError(chart_id)


def _clear(out_dir: Path) -> None:
    for name in RQS:
        shutil.rmtree(out_dir / name, ignore_errors=True)
    for name in ("manifest.json", "load_report.csv", "runs.csv"):
        (out_dir / name).unlink(missing_ok=True)
    shutil.rmtree(out_dir / "tables", ignore_errors=True)


def _write_rq(rq: str, charts: list[dict[str, Any]], out: Output, params: Params) -> None:
    plots.setup()
    for chart in charts:
        if chart["kind"] != "table" and plots.has_values(chart):
            for path in plots.render(chart, out.root / rq / "figures", params):
                out.register(path, chart_group(chart["id"]), f"Figure of {chart['id']}")
    out.text(f"{rq}/panel_summary.json", dumps_stable(panel.summary(rq, charts)), group=f"panel_{rq}", description=f"Panel summary of {rq}")


def _manifest_fields(ds: Dataset, params: Params, limits: ScalabilityLimits) -> dict[str, Any]:
    excluded = {status: sum(1 for run in ds.runs if run.status == status) for status in RUN_STATUSES if status != "ok"}
    matrices: dict[str, int] = {}
    for run in ds.runs:
        matrices[run.matrix] = matrices.get(run.matrix, 0) + 1
    return {
        "format": 1,
        "generator": f"analysis {__version__}",
        "command": "python -m analysis.run",
        "code_sha256": code_sha256(),
        "power_model": load_power_model().to_dict(),
        "placement": load_placement_table().to_dict(),
        "scalability_limits": limits.to_dict(),
        "versions": versions(),
        "params": params.to_dict(),
        "matrices": dict(sorted(matrices.items())),
        "runs_found": len(ds.runs),
        "runs_included": sum(1 for run in ds.runs if run.included),
        "runs_excluded": excluded,
    }


def analyse(data: Path, out_dir: Path, params: Params, matrices: list[str] | None = None, limits_file: Path = LIMITS_FILE) -> dict[str, Any]:
    limits = load_scalability_limits(limits_file)
    ds = load(data, matrices)
    _clear(out_dir)
    out = Output(out_dir)
    charts = {RQ1: rq1.analyse(ds, params, out, limits), RQ2: rq2.analyse(ds, params, out), RQ3: rq3.analyse(ds, params, out)}
    for rq in RQS:
        _write_rq(rq, charts[rq], out, params)
    out.table("", "runs", ds.run_frame(), group=LOAD_GROUP, description="Every run with its factors, status and inclusion")
    out.table("", "load_report", ds.issue_frame(), group=LOAD_GROUP, description="Excluded runs with reasons, and data problems")
    for rq, groups in SUMMARY_GROUPS.items():
        ds.reads[f"panel_{rq}"] = set().union(*(ds.reads.get(group, set()) for group in groups))
    fields = _manifest_fields(ds, params, limits)
    out.manifest(fields, ds.reads, ds.root)
    return fields


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m analysis.run")
    parser.add_argument("data", type=Path)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--matrix", action="append")
    parser.add_argument("--params", type=Path)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--n-boot", type=int)
    parser.add_argument("--limits", type=Path, default=LIMITS_FILE)
    parser.add_argument("--lang", nargs="+", choices=["en", "tr"])
    parser.add_argument("--formats", nargs="+", choices=["png", "svg"])
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.data.is_dir():
        print(f"data folder not found: {args.data}", file=sys.stderr)
        return 2
    try:
        params = update_params(Params(), json.loads(args.params.read_text(encoding="utf-8"))) if args.params else Params()
        changes = {key: value for key, value in (("seed", args.seed), ("n_boot", args.n_boot), ("langs", args.lang), ("formats", args.formats)) if value is not None}
        params = update_params(params, changes)
        fields = analyse(args.data, args.out, params, args.matrix, args.limits)
    except (DataSelectionError, ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps({key: fields[key] for key in ("matrices", "runs_found", "runs_included", "runs_excluded")}, sort_keys=True))
    print(f"outputs: {args.out}")
    return 0 if fields["runs_included"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
