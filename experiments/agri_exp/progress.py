from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any, Callable, Iterable

from .live import atomic_write

PROGRESS_FILE = "progress.json"
FORMAT = 1
HEARTBEAT_S = 10.0
META_KEYS = (
    "phases", "status", "error", "gaps", "warnings",
    "profile_check", "infra_check", "session_purge", "placement_check", "panel_check", "clock_window",
    "store_forward_check", "sync_check", "anomaly_mode_check",
    "firmware_check", "config", "config_check", "wifi_link",
)


def meta_snapshot(meta: dict[str, Any] | None) -> dict[str, Any]:
    if not meta:
        return {}
    out = {key: copy.deepcopy(meta[key]) for key in META_KEYS if key in meta}
    link = out.get("wifi_link")
    if isinstance(link, dict):
        out["wifi_link"] = {key: link.get(key) for key in ("wifi", "method", "block", "txpower", "band_dbm", "warmup_rssi_dbm")}
    config = out.get("config")
    if isinstance(config, dict):
        out["config"] = {key: config.get(key) for key in ("channel", "cfg")}
    return out


class Progress:
    def __init__(self, state_dir: Path, target: str, clock: Callable[[], float], warn: Callable[[str], None] = print,
                 heartbeat_s: float = HEARTBEAT_S):
        self.path = Path(state_dir) / PROGRESS_FILE
        self.target = target
        self.clock = clock
        self.warn_out = warn
        self.heartbeat_s = heartbeat_s
        self.planned: list[str] = []
        self.run_id: str | None = None
        self.meta: dict[str, Any] = {}
        self.operator: dict[str, Any] | None = None
        self.last_error: dict[str, Any] | None = None
        self.eta: dict[str, Any] = {}
        self.campaign: dict[str, Any] = {}
        self.failures = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _body(self) -> dict[str, Any]:
        return {
            "format": FORMAT,
            "target": self.target,
            "run_id": self.run_id,
            "planned": list(self.planned),
            "meta": self.meta,
            "operator": self.operator,
            "last_error": self.last_error,
            "eta": self.eta,
            "campaign": self.campaign,
            "updated_at": self.clock(),
        }

    def write(self) -> bool:
        with self._lock:
            try:
                atomic_write(self.path, json.dumps(self._body(), indent=1, default=str))
                return True
            except (OSError, TypeError, ValueError) as error:
                self.failures += 1
                self.warn_out(f"  warning: {self.path.name} not written: {error}")
                return False

    def start_run(self, run_id: str, planned: Iterable[str]) -> None:
        self.run_id = run_id
        self.planned = list(planned)
        self.meta = {}
        self.operator = None
        self.last_error = None
        self.write()

    def update(self, meta: dict[str, Any] | None, eta: dict[str, Any] | None = None, campaign: dict[str, Any] | None = None) -> None:
        self.meta = meta_snapshot(meta)
        if eta is not None:
            self.eta = eta
        if campaign is not None:
            self.campaign = campaign
        self.write()

    def wait_operator(self, text: str) -> None:
        self.operator = {"text": text[:400], "since": self.clock()}
        self.write()

    def operator_done(self) -> None:
        self.operator = None
        self.write()

    def fail(self, message: str, kind: str = "campaign") -> None:
        self.last_error = {"kind": kind, "message": message[:400], "at": self.clock()}
        self.write()

    def idle(self, campaign: dict[str, Any] | None = None) -> None:
        self.run_id = None
        self.planned = []
        self.meta = {}
        self.operator = None
        self.eta = {}
        if campaign is not None:
            self.campaign = campaign
        self.write()

    def start_heartbeat(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._beat, name="progress-heartbeat", daemon=True)
        self._thread.start()

    def _beat(self) -> None:
        while not self._stop.wait(self.heartbeat_s):
            self.write()

    def stop_heartbeat(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


class EtaTracker:
    def __init__(self) -> None:
        self.actual = 0.0
        self.estimated = 0.0

    def record(self, actual_s: float, estimated_s: float) -> None:
        if actual_s > 0 and estimated_s > 0:
            self.actual += actual_s
            self.estimated += estimated_s

    def ratio(self) -> float:
        return self.actual / self.estimated if self.estimated > 0 else 1.0

    def eta(self, now: float, run_started: float, run_estimate_s: float, remaining_estimates: Iterable[float],
            phase_end: float | None) -> dict[str, Any]:
        ratio = self.ratio()
        remaining = list(remaining_estimates)
        run_end = max(now, run_started + run_estimate_s * ratio)
        return {
            "phase_end": phase_end,
            "run_end": round(run_end, 1),
            "campaign_end": round(run_end + sum(remaining) * ratio, 1),
            "remaining_runs": len(remaining),
            "ratio": round(ratio, 3),
        }
