from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from .config import ARCHS, FAULTS, FIELD_MATRICES, MAIN_HUB, PROFILES, RUN_STATUSES, normalise_profile

META_FILE = "meta.json"
ISSUE_COLUMNS = ["severity", "matrix", "run_id", "status", "code", "detail"]
WIFI_LEVELS = ("normal", "weak")
SEVERITY_ORDER = {"excluded": 0, "error": 1, "warning": 2, "info": 3}
CLOCK_LIMIT_MS = 1.0
TEXT_COLUMNS = {"run_id", "msg_id", "device_id", "arch", "profile", "broker", "phase", "iface", "series", "vm", "service",
                "job", "metric", "labels", "kind", "field", "episode", "mode", "action", "reason", "fault", "target",
                "node", "event", "is_anomaly", "tls"}


class DataSelectionError(ValueError):
    pass


def number(value: Any) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return math.nan
    return result if math.isfinite(result) else math.nan


@dataclass
class Run:
    run_id: str
    matrix: str
    folder: str
    meta: dict[str, Any]
    status: str
    kind: str = ""
    included: bool = False
    reason: str = ""
    arch: str = ""
    profile: str = ""
    devices: int = 0
    interval_s: float = math.nan
    outage_s: float = 0.0
    store_forward: bool | None = None
    rep: int = 0
    tls: bool | None = None
    fault: str = ""
    fault_s: float = math.nan
    window_start: float = math.nan
    window_end: float = math.nan
    window_s: float = math.nan
    max_clock_ms: float = math.nan
    profile_check: str = ""
    dropped: float = math.nan
    wifi: str = "normal"
    hub_label: str = MAIN_HUB[0]
    hub_profile: str = MAIN_HUB[1]

    @property
    def main_hub(self) -> bool:
        return (self.hub_label, self.hub_profile) == MAIN_HUB


@dataclass
class Dataset:
    root: Path
    runs: list[Run]
    issues: list[dict[str, str]] = field(default_factory=list)
    reads: dict[str, set[str]] = field(default_factory=dict)
    _cache: dict[tuple[str, str], pd.DataFrame | None] = field(default_factory=dict)
    _reported: set[tuple[str, str]] = field(default_factory=set)

    def included(self, kind: str) -> list[Run]:
        return [run for run in self.runs if run.included and run.kind == kind and run.main_hub]

    def hub_variants(self, kind: str) -> dict[tuple[str, str], list[Run]]:
        variants: dict[tuple[str, str], list[Run]] = {}
        for run in self.runs:
            if run.included and run.kind == kind and not run.main_hub:
                variants.setdefault((run.hub_label, run.hub_profile), []).append(run)
        return dict(sorted(variants.items()))

    def field_runs(self) -> list[Run]:
        return [run for run in self.runs if run.included and run.kind in ("f1", "f2")]

    def issue(self, run: Run | None, severity: str, code: str, detail: str) -> None:
        self.issues.append({"severity": severity, "matrix": run.matrix if run else "", "run_id": run.run_id if run else "",
                            "status": run.status if run else "", "code": code, "detail": detail})

    def read(self, run: Run, name: str, group: str, required: bool = True) -> pd.DataFrame | None:
        folder = self.root / run.folder
        path = folder / name
        files = self.reads.setdefault(group, set())
        files.add((folder / META_FILE).relative_to(self.root).as_posix())
        key = (run.folder, name)
        if key not in self._cache:
            self._cache[key] = _read_csv(path)
        frame = self._cache[key]
        if path.is_file():
            files.add(path.relative_to(self.root).as_posix())
        if frame is None and required and key not in self._reported:
            self._reported.add(key)
            self.issue(run, "error", "missing_file", f"{name} is missing or unreadable, this run is left out of what needs it")
        return frame

    def issue_frame(self) -> pd.DataFrame:
        rows = sorted(self.issues, key=lambda row: (SEVERITY_ORDER.get(row["severity"], 9), row["matrix"], row["run_id"], row["code"], row["detail"]))
        return pd.DataFrame(rows, columns=ISSUE_COLUMNS)

    def run_frame(self) -> pd.DataFrame:
        rows = []
        for run in self.runs:
            rows.append({"matrix": run.matrix, "run_id": run.run_id, "kind": run.kind, "status": run.status, "included": run.included,
                         "reason": run.reason, "arch": run.arch, "profile": run.profile, "devices": run.devices or None,
                         "interval_s": run.interval_s, "outage_s": run.outage_s, "store_forward": run.store_forward,
                         "tls": run.tls, "fault": run.fault, "fault_s": run.fault_s, "rep": run.rep, "window_s": run.window_s,
                         "max_abs_clock_offset_ms": run.max_clock_ms, "profile_check": run.profile_check,
                         "decision_anomaly_dropped_total": run.dropped})
        return pd.DataFrame(rows, columns=["matrix", "run_id", "kind", "status", "included", "reason", "arch", "profile", "devices",
                                           "interval_s", "outage_s", "store_forward", "tls", "fault", "fault_s", "rep", "window_s",
                                           "max_abs_clock_offset_ms", "profile_check", "decision_anomaly_dropped_total"])


def _read_csv(path: Path) -> pd.DataFrame | None:
    if not path.is_file():
        return None
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            header = next(csv.reader(stream), [])
        dtype = {column: str for column in header if column in TEXT_COLUMNS}
        return pd.read_csv(path, dtype=dtype, keep_default_na=True)
    except (OSError, ValueError, pd.errors.ParserError):
        return None


def _find_run_folders(root: Path, depth: int = 3) -> list[Path]:
    if (root / META_FILE).is_file():
        return [root]
    found = []
    if depth == 0:
        return found
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith(("_", ".")):
            continue
        found += _find_run_folders(child, depth - 1)
    return found


def _read_meta(path: Path) -> tuple[dict[str, Any] | None, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return None, type(error).__name__
    return (data, "") if isinstance(data, dict) else (None, "not a JSON object")


def _matrix_name(meta: dict[str, Any], folder: Path, root: Path) -> str:
    matrix = meta.get("matrix")
    if isinstance(matrix, dict) and matrix.get("name"):
        return str(matrix["name"])
    return folder.parent.name if folder.parent != root else root.name


def _exclusion_detail(meta: dict[str, Any], status: str) -> str:
    parts = [f"status {status}"]
    if meta.get("error"):
        parts.append(str(meta["error"]))
    gaps = meta.get("gaps") or []
    if gaps:
        parts.append("gaps: " + "; ".join(f"{gap.get('kind')}: {gap.get('detail')}" for gap in gaps if isinstance(gap, dict)))
    missing = meta.get("missing_containers") or []
    if missing:
        parts.append("missing containers: " + ", ".join(str(item) for item in missing))
    return ". ".join(parts)


def _section(meta: dict[str, Any], key: str) -> dict[str, Any]:
    value = meta.get(key)
    return value if isinstance(value, dict) else {}


def _fill_condition(run: Run) -> str:
    condition = _section(run.meta, "condition")
    window = _section(run.meta, "window")
    run.arch = str(condition.get("arch", ""))
    rep = number(condition.get("rep"))
    run.rep = int(rep) if math.isfinite(rep) else 0
    run.window_start, run.window_end = number(window.get("start")), number(window.get("end"))
    run.window_s = number(window.get("seconds"))
    if not math.isfinite(run.window_s):
        run.window_s = run.window_end - run.window_start
    run.max_clock_ms = number(_section(run.meta, "clock_offset").get("max_abs_offset_ms"))
    run.profile_check = str(_section(run.meta, "profile_check").get("status", ""))
    run.dropped = number(_section(run.meta, "counters").get("decision_anomaly_dropped_total"))
    field_kind = FIELD_MATRICES.get(run.matrix)
    if field_kind:
        run.hub_label = str(run.meta.get("hub_label") or MAIN_HUB[0])
        run.hub_profile = str(run.meta.get("hub_profile") or MAIN_HUB[1])
    if field_kind == "f1":
        run.kind = "f1"
        tls = condition.get("tls")
        run.tls = tls if isinstance(tls, bool) else None
        run.wifi = str(condition.get("wifi") or "normal")
    elif field_kind == "f2":
        run.kind = "f2"
        run.fault = str(condition.get("fault", ""))
        run.fault_s = number(condition.get("fault_s"))
    else:
        run.profile = normalise_profile(condition.get("profile", ""))
        devices = number(condition.get("devices"))
        run.devices = int(devices) if math.isfinite(devices) else 0
        run.interval_s = number(condition.get("interval_s"))
        outage = number(condition.get("outage_s"))
        run.outage_s = outage if math.isfinite(outage) else 0.0
        forward = condition.get("store_forward")
        run.store_forward = forward if isinstance(forward, bool) else None
        run.kind = "outage" if run.outage_s > 0 else "latency"
    return _condition_problem(run)


def _condition_problem(run: Run) -> str:
    if run.arch not in ARCHS:
        return f"unknown arch {run.arch!r}"
    if not math.isfinite(run.window_start) or not math.isfinite(run.window_end) or not run.window_s > 0:
        return "no measurement window"
    if run.kind == "f1":
        if run.wifi not in WIFI_LEVELS:
            return f"unknown wifi {run.wifi!r}"
        return "" if run.tls is not None else "condition.tls is not a boolean"
    if run.kind == "f2":
        if run.fault not in FAULTS:
            return f"unknown fault {run.fault!r}"
        return "" if run.fault_s > 0 else "condition.fault_s missing"
    if run.profile not in PROFILES:
        return f"unknown profile {run.profile!r}"
    if run.devices <= 0 or not run.interval_s > 0:
        return "devices or interval_s missing"
    if run.kind == "outage" and run.store_forward is None:
        return "condition.store_forward is not a boolean"
    return ""


def _check_index(dataset: Dataset, folder: Path) -> None:
    path = folder / "index.csv"
    if not path.is_file():
        return
    dataset.reads.setdefault("load", set()).add(path.relative_to(dataset.root).as_posix())
    by_id = {run.run_id: run for run in dataset.runs if (dataset.root / run.folder).parent == folder}
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
    except (OSError, ValueError):
        dataset.issue(None, "warning", "index_unreadable", path.relative_to(dataset.root).as_posix())
        return
    for row in rows:
        run = by_id.get(row.get("run_id", ""))
        if run is None:
            dataset.issue(None, "warning", "index_without_folder", f"{row.get('run_id')} is in index.csv but has no folder")
        elif row.get("status") != run.status:
            dataset.issue(run, "warning", "index_status_differs", f"index.csv says {row.get('status')}, meta.json says {run.status}")


def _warn(dataset: Dataset, run: Run) -> None:
    if run.profile_check == "fail":
        dataset.issue(run, "warning", "profile_check_failed", "meta.json has status ok with a failed profile check")
    if math.isfinite(run.max_clock_ms) and run.max_clock_ms > CLOCK_LIMIT_MS:
        dataset.issue(run, "warning", "clock_offset_high", f"maximum clock offset {run.max_clock_ms:g} ms is above {CLOCK_LIMIT_MS:g} ms")
    if math.isfinite(run.dropped) and run.dropped > 0:
        dataset.issue(run, "warning", "anomaly_scoring_dropped", f"decision_anomaly_dropped_total {run.dropped:g}: anomaly metrics cover fewer readings")


def _wanted_matrices(candidates: list[tuple[Path, dict[str, Any], str]], matrices: list[str] | None) -> set[str]:
    names = {name for _, _, name in candidates}
    virtual = sorted(names - set(FIELD_MATRICES))
    if matrices:
        unknown = sorted(set(matrices) - names)
        if unknown:
            raise DataSelectionError("no runs for matrix: " + ", ".join(unknown))
        return set(matrices) | set(FIELD_MATRICES)
    if len(virtual) > 1:
        raise DataSelectionError("several virtual matrices would be pooled: " + ", ".join(virtual) + ". Choose one with --matrix")
    return set(virtual) | set(FIELD_MATRICES)


def load(root: Path, matrices: list[str] | None = None) -> Dataset:
    root = Path(root).resolve()
    candidates = []
    broken = []
    for folder in _find_run_folders(root):
        meta, problem = _read_meta(folder / META_FILE)
        if meta is None:
            broken.append((folder, problem))
        else:
            candidates.append((folder, meta, _matrix_name(meta, folder, root)))
    wanted = _wanted_matrices(candidates, matrices)
    runs: list[Run] = []
    dataset = Dataset(root, runs)
    files = dataset.reads.setdefault("load", set())
    for folder, problem in broken:
        files.add((folder / META_FILE).relative_to(root).as_posix())
        dataset.issue(None, "excluded", "meta_unreadable", f"{folder.relative_to(root).as_posix()}: {problem}")
    for folder, meta, matrix in candidates:
        if matrix not in wanted:
            continue
        files.add((folder / META_FILE).relative_to(root).as_posix())
        status = str(meta.get("status", ""))
        run = Run(str(meta.get("run_id", folder.name)), matrix, folder.relative_to(root).as_posix(), meta, status)
        problem = _fill_condition(run)
        if status not in RUN_STATUSES:
            run.reason = f"unknown status {status!r}"
            dataset.issue(run, "excluded", "status_unknown", run.reason)
        elif status != "ok":
            run.reason = _exclusion_detail(meta, status)
            dataset.issue(run, "excluded", f"status_{status}", run.reason)
        elif problem:
            run.reason = problem
            dataset.issue(run, "excluded", "bad_condition", problem)
        else:
            run.included = True
            _warn(dataset, run)
        runs.append(run)
    runs.sort(key=lambda item: (item.matrix, item.run_id))
    for parent in sorted({(root / run.folder).parent for run in runs}):
        if parent == root or root in parent.parents:
            _check_index(dataset, parent)
    return dataset
