from __future__ import annotations

import logging
import multiprocessing
import os
import queue
import signal
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

log = logging.getLogger("decision")

PARENT_POLL_S = 1.0
RESULT_POLL_S = 0.5
STOP_PUT_S = 1.0
STOP_JOIN_S = 5.0
KILL_JOIN_S = 2.0


@dataclass(frozen=True)
class Score:
    score: float
    is_anomaly: bool
    infer_s: float


@dataclass(frozen=True)
class Outcome:
    reading: dict[str, Any]
    score: Optional[Score]
    trainings: tuple[float, ...]


def worker_main(inputs, outputs, parent_pid: int) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    from .anomaly import AnomalyDetector

    trainings: list[float] = []
    detector = AnomalyDetector(on_train=trainings.append)
    while True:
        try:
            reading = inputs.get(timeout=PARENT_POLL_S)
        except queue.Empty:
            if os.getppid() != parent_pid:
                return
            continue
        if reading is None:
            outputs.put(None)
            return
        try:
            result = detector.score(reading["device_id"], reading.get("soil_moisture"), reading.get("temp_c"), reading.get("humidity"), reading.get("soil_temp_c"))
        except Exception:
            log.exception("anomaly scoring failed")
            trainings.clear()
            continue
        score = None if result is None else Score(result.score, result.is_anomaly, result.infer_s)
        outputs.put(Outcome(reading, score, tuple(trainings)))
        trainings.clear()


class ProcessScorer:
    def __init__(
        self,
        queue_size: int,
        on_outcome: Callable[[Outcome], None],
        on_failure: Callable[[str], None],
        target: Callable[..., None] = worker_main,
    ):
        context = multiprocessing.get_context("spawn")
        self.inputs = context.Queue(maxsize=queue_size)
        self.outputs = context.Queue()
        self.process = context.Process(target=target, args=(self.inputs, self.outputs, os.getpid()), name="anomaly", daemon=True)
        self.on_outcome = on_outcome
        self.on_failure = on_failure
        self._stopping = threading.Event()
        self._reader: Optional[threading.Thread] = None

    def start(self) -> None:
        self.process.start()
        self._reader = threading.Thread(target=self._read_loop, name="anomaly-results", daemon=True)
        self._reader.start()

    def submit(self, reading: dict[str, Any]) -> bool:
        try:
            self.inputs.put_nowait(reading)
        except queue.Full:
            return False
        return True

    def qsize(self) -> int:
        try:
            return self.inputs.qsize()
        except NotImplementedError:
            return 0

    def _read_loop(self) -> None:
        while True:
            try:
                outcome = self.outputs.get(timeout=RESULT_POLL_S)
            except queue.Empty:
                if self.process.is_alive():
                    continue
                if not self._stopping.is_set():
                    self.on_failure(f"anomaly process exited with code {self.process.exitcode}")
                return
            except (EOFError, OSError):
                if not self._stopping.is_set():
                    self.on_failure("anomaly result queue closed")
                return
            if outcome is None:
                if not self._stopping.is_set():
                    self.on_failure("anomaly process stopped")
                return
            try:
                self.on_outcome(outcome)
            except Exception:
                log.exception("anomaly result handling failed")

    def stop(self) -> None:
        self._stopping.set()
        if self.process.pid is None:
            self.inputs.cancel_join_thread()
            return
        try:
            self.inputs.put(None, timeout=STOP_PUT_S)
        except (queue.Full, ValueError, OSError):
            pass
        self.process.join(STOP_JOIN_S)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(KILL_JOIN_S)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(KILL_JOIN_S)
        self.inputs.cancel_join_thread()
        if self._reader is not None:
            self._reader.join(STOP_JOIN_S)
            self._reader = None
