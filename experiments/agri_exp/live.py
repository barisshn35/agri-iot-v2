from __future__ import annotations

import math
import os
import tempfile
import threading
import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from agri_common import schema

from .prom import Prometheus

WINDOW_S = 10
WINDOW_COUNT = 90
LIVE_INTERVAL_S = 5.0
CURRENT_FILE = "current.json"
LIVE_FILE = "live.json"
TEXTFILE_NAME = "agri_orchestrator.prom"
IDLE = "idle"
RESULT_TOPIC_PREFIX = "agri/results/"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def percentile(values: Iterable[float], fraction: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low), 3)


def window_start(moment: float) -> int:
    return int(moment // WINDOW_S) * WINDOW_S


class StatePublisher:
    def __init__(self, state_dir: Path, textfile_dir: str, clock: Callable[[], float], warn: Callable[[str], None] = print):
        self.state_dir = Path(state_dir)
        self.textfile_dir = textfile_dir
        self.clock = clock
        self.warn_out = warn
        self.results_total = 0
        self.phase = IDLE
        self._warned: set[str] = set()
        self._lock = threading.Lock()

    def _warn(self, message: str) -> None:
        if message not in self._warned:
            self._warned.add(message)
            self.warn_out(f"  warning: {message}")

    def _write(self, path: Path, text: str) -> None:
        try:
            atomic_write(path, text)
        except OSError as error:
            self._warn(f"cannot write {path}: {error}")

    def _write_json(self, name: str, data: Mapping[str, Any]) -> None:
        self._write(self.state_dir / name, json.dumps({**data, "updated_at": self.clock()}, indent=1))

    def write_current(self, data: Mapping[str, Any]) -> None:
        self.phase = str(data["phase"])
        self._write_json(CURRENT_FILE, data)
        self.write_textfile()

    def write_live(self, run_id: str | None, windows: list[dict[str, Any]]) -> None:
        self._write_json(LIVE_FILE, {"run_id": run_id, "windows": windows})

    def write_textfile(self) -> None:
        if not self.textfile_dir:
            return
        with self._lock:
            text = (
                "# HELP agri_run_phase Current orchestrator phase, one series with value 1.\n"
                "# TYPE agri_run_phase gauge\n"
                f'agri_run_phase{{phase="{self.phase}"}} 1\n'
                "# HELP agri_run_results_total Unique result records received by the orchestrator since it started.\n"
                "# TYPE agri_run_results_total counter\n"
                f"agri_run_results_total {self.results_total}\n"
            )
            self._write(Path(self.textfile_dir) / TEXTFILE_NAME, text)

    def add_result(self) -> None:
        with self._lock:
            self.results_total += 1

    def idle(self, profile: str | None = None, wan_state: str | None = None, done: int = 0, total: int = 0) -> None:
        moment = self.clock()
        self.write_current(
            {
                "phase": IDLE,
                "run_id": None,
                "family": None,
                "condition": None,
                "round": None,
                "phase_started_at": moment,
                "phase_ends_at": None,
                "done": done,
                "total": total,
                "eta_s": None,
                "placement": None,
                "profile": profile,
                "wan_state": wan_state,
            }
        )
        self.write_live(None, [])


class LiveMonitor:
    def __init__(
        self,
        run_id: str,
        publisher: StatePublisher,
        prometheus: Prometheus,
        clock: Callable[[], float],
        decision_vms: list[str],
        queue_vms: list[str],
        interval_s: float = LIVE_INTERVAL_S,
        warn: Callable[[str], None] = print,
    ):
        self.run_id = run_id
        self.publisher = publisher
        self.prometheus = prometheus
        self.clock = clock
        self.interval_s = interval_s
        self.warn = warn
        self.first_window = window_start(clock())
        self.decision_selector = "|".join(decision_vms)
        self.queue_selector = "|".join(queue_vms)
        self._prefix = f"{run_id}."
        self._seen: set[str] = set()
        self._counts: dict[int, int] = {}
        self._latencies: dict[int, list[float]] = {}
        self._metrics: dict[int, dict[str, Any]] = {}
        self._commands: dict[int, float | None] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def on_message(self, topic: str, payload: bytes, rx_ts: float) -> None:
        if not topic.startswith(RESULT_TOPIC_PREFIX):
            return
        try:
            message = schema.parse("results", payload)
        except schema.InvalidMessage:
            return
        msg_id = message["msg_id"]
        if not msg_id.startswith(self._prefix):
            return
        window = window_start(rx_ts)
        with self._lock:
            if msg_id in self._seen:
                return
            self._seen.add(msg_id)
            self._counts[window] = self._counts.get(window, 0) + 1
            self._latencies.setdefault(window, []).append((message["t_actuator"] - message["t_sensor"]) * 1000)
        self.publisher.add_result()

    def _query(self, query: str, at: float) -> tuple[bool, float | None]:
        self.prometheus.reset()
        rows = self.prometheus.query(query, at)
        if self.prometheus.failures:
            return False, None
        return True, rows[0][1] if rows else None

    def _commands_at(self, moment: int) -> tuple[bool, float | None]:
        if moment in self._commands:
            return True, self._commands[moment]
        ok, value = self._query(f'sum(decision_commands_total{{job="decision",vm=~"{self.decision_selector}"}})', moment)
        if ok:
            self._commands[moment] = value
        return ok, value

    def _window_metrics(self, window: int) -> dict[str, Any] | None:
        end = window + WINDOW_S
        ok, before = self._commands_at(window)
        if not ok:
            return None
        ok, after = self._commands_at(end)
        if not ok:
            return None
        ok, queue = self._query(f'sum(sf_queue_length{{job=~"gateway|decision",vm=~"{self.queue_selector}"}})', end)
        if not ok:
            return None
        ok, cpu = self._query(
            f'sum(rate(container_cpu_usage_seconds_total{{job="cadvisor",vm=~"{self.decision_selector}",'
            f'name=~"agri-[a-z]+-decision-[0-9]+"}}[60s]))',
            end,
        )
        if not ok:
            return None
        expected = None if before is None or after is None else max(0, int(round(after - before)))
        return {"n_expected": expected, "queue_len": queue, "decision_cpu": cpu}

    def windows(self, now: float) -> list[dict[str, Any]]:
        current = window_start(now)
        first = max(self.first_window, current - (WINDOW_COUNT - 1) * WINDOW_S)
        reachable = True
        rows = []
        for window in range(first, current + 1, WINDOW_S):
            if window < current and window not in self._metrics and reachable:
                metrics = self._window_metrics(window)
                if metrics is None:
                    reachable = False
                else:
                    self._metrics[window] = metrics
            metrics = self._metrics.get(window, {})
            with self._lock:
                latencies = list(self._latencies.get(window, ()))
                count = self._counts.get(window, 0)
            rows.append(
                {
                    "t": window,
                    "n_results": count,
                    "n_expected": metrics.get("n_expected"),
                    "p50_ms": percentile(latencies, 0.5),
                    "p95_ms": percentile(latencies, 0.95),
                    "queue_len": metrics.get("queue_len"),
                    "decision_cpu": metrics.get("decision_cpu"),
                }
            )
        for store in (self._metrics, self._commands):
            for key in [key for key in store if key < first - WINDOW_S]:
                del store[key]
        with self._lock:
            for store in (self._counts, self._latencies):
                for key in [key for key in store if key < first]:
                    del store[key]
        return rows

    def tick(self) -> None:
        try:
            windows = self.windows(self.clock())
        except Exception as error:
            self.warn(f"  warning: live windows not computed: {error}")
            return
        self.publisher.write_live(self.run_id, windows)
        self.publisher.write_textfile()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            self.tick()

    def start(self) -> None:
        self.tick()
        self._thread = threading.Thread(target=self._loop, name="live-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30)
            self._thread = None
        self.tick()
