from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any, Iterable

META_FILE = "meta.json"
CAMPAIGN_FILE = "campaign.json"
IGNORED_FOLDERS = {"_attempts"}
_SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_ROUND = re.compile(r"-k(\d+)$")
RUN_COLUMNS = ["run_id", "family", "round", "arch", "profile", "devices", "outage_s", "store_forward", "status",
               "reason", "clock_offset_ms", "profile_check", "store_forward_check", "duration_s"]
FILTERS = ("status", "family", "arch", "profile")


class CampaignError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _number(value: Any) -> float | int | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _check(block: Any) -> bool | None:
    if not isinstance(block, dict):
        return None
    if isinstance(block.get("ok"), bool):
        return block["ok"]
    return {"pass": True, "fail": False}.get(block.get("status"))


def _duration(phases: Any) -> float | None:
    if not isinstance(phases, dict):
        return None
    moments = [value for value in phases.values() if _number(value) is not None]
    if len(moments) < 2:
        return None
    return round(max(moments) - min(moments), 1)


def _reason(meta: dict[str, Any]) -> str | None:
    error = meta.get("error")
    if isinstance(error, str) and error:
        return error[:300]
    gaps = meta.get("gaps")
    if isinstance(gaps, list) and gaps:
        details = [str(gap.get("detail") or gap.get("kind")) for gap in gaps if isinstance(gap, dict)]
        return "; ".join(details)[:300] or None
    return None


def run_row(meta: dict[str, Any]) -> dict[str, Any]:
    condition = meta.get("condition") if isinstance(meta.get("condition"), dict) else {}
    clock = meta.get("clock_offset") if isinstance(meta.get("clock_offset"), dict) else {}
    return {
        "run_id": str(meta.get("run_id", ""))[:64],
        "family": condition.get("experiment"),
        "round": condition.get("rep"),
        "arch": condition.get("arch"),
        "profile": condition.get("profile"),
        "devices": condition.get("devices"),
        "outage_s": condition.get("outage_s"),
        "store_forward": condition.get("store_forward"),
        "status": str(meta.get("status", "unknown"))[:32],
        "reason": _reason(meta),
        "clock_offset_ms": _number(clock.get("max_abs_offset_ms")),
        "profile_check": _check(meta.get("profile_check")),
        "store_forward_check": _check(meta.get("store_forward_check")),
        "duration_s": _duration(meta.get("phases")),
    }


class CampaignStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._cache: dict[Path, tuple[float, dict[str, Any] | None]] = {}

    def matrices(self) -> list[str]:
        if not self.root.is_dir():
            return []
        out = []
        for child in sorted(self.root.iterdir()):
            if child.is_dir() and _SAFE_NAME.fullmatch(child.name) and not child.name.startswith((".", "_")):
                out.append(child.name)
        return out

    def _meta_row(self, path: Path) -> dict[str, Any] | None:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        cached = self._cache.get(path)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            data = json.loads(path.read_bytes())
            row = run_row(data) if isinstance(data, dict) else None
        except (OSError, ValueError, RecursionError):
            row = None
        self._cache[path] = (mtime, row)
        return row

    def runs(self, matrix: str) -> list[dict[str, Any]]:
        if matrix not in self.matrices():
            raise CampaignError("unknown_matrix")
        rows = []
        for child in sorted((self.root / matrix).iterdir()):
            if child.is_dir() and child.name not in IGNORED_FOLDERS:
                row = self._meta_row(child / META_FILE)
                if row is not None:
                    rows.append(row)
        return rows

    def plan(self, matrix: str) -> list[str]:
        try:
            data = json.loads((self.root / matrix / CAMPAIGN_FILE).read_bytes())
        except (OSError, ValueError, RecursionError):
            return []
        plan = data.get("plan") if isinstance(data, dict) else None
        return [item for item in plan if isinstance(item, str)] if isinstance(plan, list) else []

    def progress(self, matrix: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups: dict[tuple[str, int | None], dict[str, Any]] = {}

        def group(family: Any, round_number: Any) -> dict[str, Any]:
            key = (str(family), round_number if isinstance(round_number, int) else None)
            return groups.setdefault(key, {"family": key[0], "round": key[1], "total": 0, "ended": 0, "ok": 0})

        planned = self.plan(matrix)
        for run_id in planned:
            found = _ROUND.search(run_id)
            group(run_id.split("-", 1)[0], int(found.group(1)) if found else None)["total"] += 1
        for row in rows:
            entry = group(row["family"], row["round"])
            if not planned:
                entry["total"] += 1
            if row["status"] != "running":
                entry["ended"] += 1
            if row["status"] == "ok":
                entry["ok"] += 1
        return [groups[key] for key in sorted(groups, key=lambda k: (k[0], k[1] is None, k[1] or 0))]


def filter_runs(rows: Iterable[dict[str, Any]], filters: dict[str, str | None]) -> list[dict[str, Any]]:
    wanted = {key: value for key, value in filters.items() if value}
    return [row for row in rows if all(str(row.get(key)) == value for key, value in wanted.items())]


def _safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def runs_csv(rows: Iterable[dict[str, Any]], headers: dict[str, str] | None) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([(headers or {}).get(column, column) for column in RUN_COLUMNS])
    for row in rows:
        writer.writerow([_safe_cell(row.get(column)) for column in RUN_COLUMNS])
    return "﻿" + buf.getvalue()
