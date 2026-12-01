from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

from .runprogress import run_view

log = logging.getLogger("agri.monitor.runstate")
BEAT_FUTURE_TOLERANCE_S = 5.0
IDLE = "idle"
UNKNOWN = "unknown"
CURRENT_FILE = "current.json"
LIVE_FILE = "live.json"
PROGRESS_FILE = "progress.json"
MAX_PROGRESS_BYTES = 512 * 1024
MAX_WINDOWS = 180
MAX_OUTAGES = 20
CONDITION_KEYS = ("arch", "profile", "devices", "outage_s", "store_forward")
TEXT_KEYS = ("run_id", "family", "placement", "profile", "wan_state")
NUMBER_KEYS = ("round", "phase_started_at", "phase_ends_at", "done", "total", "eta_s", "updated_at")
PHASE_STALE_S = {
    "versions": 180, "profile": 240, "reset": 660, "services": 840, "capture": 210, "fleet": 300, "fleet_stop": 300,
    "capture_stop": 120, "teardown": 660, "collect": 600, "firmware": 3600,
}
WINDOW_KEYS = ("n_results", "n_expected", "p50_ms", "p95_ms", "queue_len", "decision_cpu")


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _text(value: Any) -> str | None:
    return value[:128] if isinstance(value, str) else None


def _empty_current() -> dict[str, Any]:
    current: dict[str, Any] = {key: None for key in (*TEXT_KEYS, *NUMBER_KEYS)}
    current["condition"] = {key: None for key in CONDITION_KEYS}
    return current


def _condition(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    out: dict[str, Any] = {}
    for key in CONDITION_KEYS:
        item = source.get(key)
        out[key] = item if isinstance(item, (str, int, float, bool)) else None
    return out


class RunState:
    def __init__(self, directory: Path, stale_after_s: float):
        self.directory = Path(directory)
        self.stale_after_s = stale_after_s
        self.outages: list[dict[str, Any]] = []
        self.outage_run: str | None = None

    def current(self, now: float) -> dict[str, Any]:
        current = _empty_current()
        current.update(phase=UNKNOWN, active=True, stale=False, problem=None, phase_remaining_s=None)
        if not self.directory.is_dir():
            current["problem"] = "state_folder_missing"
            return current
        try:
            raw = (self.directory / CURRENT_FILE).read_bytes()
        except FileNotFoundError:
            current.update(phase=IDLE, active=False)
            return current
        except OSError:
            current["problem"] = "state_unreadable"
            return current
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            current["problem"] = "state_unreadable"
            return current
        phase = data.get("phase") if isinstance(data, dict) else None
        if not isinstance(phase, str) or not phase:
            current["problem"] = "state_unreadable"
            return current
        for key in TEXT_KEYS:
            current[key] = _text(data.get(key))
        for key in NUMBER_KEYS:
            current[key] = _number(data.get(key))
        current["condition"] = _condition(data.get("condition"))
        current["phase"] = phase[:64]
        current["active"] = phase != IDLE
        if current["active"]:
            progress = self._progress_of(current["run_id"])
            if progress is not None:
                current["stale"] = self._beat_stale(progress, now)
            else:
                updated = current["updated_at"]
                ends = current["phase_ends_at"]
                limit = self.stale_after_s if ends is not None else max(self.stale_after_s, PHASE_STALE_S.get(current["phase"], 0))
                old = updated is not None and now - updated > limit
                current["stale"] = updated is None or (old and (ends is None or now - ends > self.stale_after_s))
            if current["phase_ends_at"] is not None:
                current["phase_remaining_s"] = max(0.0, current["phase_ends_at"] - now)
        return current

    def _read_progress(self) -> dict[str, Any] | None:
        path = self.directory / PROGRESS_FILE
        try:
            if path.stat().st_size > MAX_PROGRESS_BYTES:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) else None

    def _progress_of(self, run_id: str | None) -> dict[str, Any] | None:
        data = self._read_progress()
        if data is None or run_id is None or data.get("run_id") != run_id:
            return None
        return data

    def _beat_stale(self, progress: dict[str, Any], now: float) -> bool:
        beat = _number(progress.get("updated_at"))
        if beat is None:
            log.warning("progress.json of %s has no valid updated_at, the run counts as stale", progress.get("run_id"))
            return True
        if beat > now + BEAT_FUTURE_TOLERANCE_S:
            log.warning("progress.json of %s has updated_at %.0f s in the future, the run counts as stale", progress.get("run_id"), beat - now)
            return True
        return now - beat > self.stale_after_s

    def progress(self, now: float) -> dict[str, Any]:
        data = self._read_progress()
        if data is None:
            return {"available": False}
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        target = "field" if data.get("target") == "field" else "virtual"
        planned = [str(item)[:32] for item in data.get("planned") or [] if isinstance(item, str)][:40]
        operator = data.get("operator") if isinstance(data.get("operator"), dict) else None
        error = data.get("last_error") if isinstance(data.get("last_error"), dict) else None
        eta = data.get("eta") if isinstance(data.get("eta"), dict) else {}
        campaign = data.get("campaign") if isinstance(data.get("campaign"), dict) else {}
        updated = _number(data.get("updated_at"))
        out: dict[str, Any] = {
            "available": True,
            "run_id": _text(data.get("run_id")),
            "updated_at": updated,
            "stale": updated is None or now - updated > self.stale_after_s,
            "operator": None if operator is None else {"text": _text(operator.get("text")) or "", "since": _number(operator.get("since"))},
            "last_error": None if error is None else {"kind": _text(error.get("kind")) or "campaign", "message": _text(error.get("message")) or "",
                                                       "at": _number(error.get("at"))},
            "eta": {key: _number(eta.get(key)) for key in ("phase_end", "run_end", "campaign_end", "remaining_runs", "ratio")},
            "campaign": {"matrix": _text(campaign.get("matrix")), "done": _number(campaign.get("done")), "total": _number(campaign.get("total"))},
        }
        out.update(run_view(meta, planned or None, now, target) if out["run_id"] else {"target": target, "steps": [], "checks": []})
        return out

    def track_outage(self, current: dict[str, Any], now: float) -> None:
        run_id = current["run_id"]
        if run_id != self.outage_run:
            self.outage_run = run_id
            self.outages = []
        down = current["active"] and (current["phase"] == "outage" or current["wan_state"] == "down")
        last = self.outages[-1] if self.outages else None
        if down and (last is None or last["end"] is not None):
            start = current["phase_started_at"] if current["phase"] == "outage" else None
            self.outages.append({"start": start if start is not None else now, "end": None})
            del self.outages[:-MAX_OUTAGES]
        elif not down and last is not None and last["end"] is None:
            last["end"] = now

    def live(self) -> dict[str, Any]:
        out: dict[str, Any] = {"run_id": None, "windows": [], "outages": [dict(o) for o in self.outages]}
        try:
            data = json.loads((self.directory / LIVE_FILE).read_bytes())
        except (OSError, ValueError, RecursionError):
            return out
        if not isinstance(data, dict):
            return out
        out["run_id"] = _text(data.get("run_id"))
        windows = data.get("windows")
        if not isinstance(windows, list):
            return out
        for item in windows[-MAX_WINDOWS:]:
            if not isinstance(item, dict) or _number(item.get("t")) is None:
                continue
            out["windows"].append({"t": item["t"], **{key: _number(item.get(key)) for key in WINDOW_KEYS}})
        return out
