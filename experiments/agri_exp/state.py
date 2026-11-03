from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

OK = "ok"
INVALID = "invalid"
INCOMPLETE = "incomplete"
FAILED = "failed"
INTERRUPTED = "interrupted"
RUNNING = "running"
RUN_STATUSES = (OK, INVALID, INCOMPLETE, FAILED, INTERRUPTED)
FORMAT = 1


class StateError(RuntimeError):
    pass


def pending_runs(plan: Iterable[str], runs: dict[str, Any], retry_failed: bool) -> list[str]:
    skipped = {OK} if retry_failed else {OK, FAILED, INCOMPLETE, INVALID}
    return [run_id for run_id in plan if (runs.get(run_id) or {}).get("status") not in skipped]


class StateFile:
    def __init__(self, path: str | Path, data: dict[str, Any]):
        self.path = Path(path)
        self.data = data

    @classmethod
    def open(cls, path: str | Path, *, matrix_name: str, matrix_sha: str, seed: int, plan: Iterable[str], now: float | None = None) -> "StateFile":
        target = Path(path)
        plan = list(plan)
        if target.exists():
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except ValueError as error:
                raise StateError(f"{target}: not valid JSON ({error}), move it away to start over") from error
            if data.get("format") != FORMAT:
                raise StateError(f"{target}: unknown state format {data.get('format')!r}")
            if data.get("matrix_sha") != matrix_sha:
                raise StateError(f"{target} belongs to another matrix or the matrix file changed")
            if set(data.get("plan", [])) != set(plan):
                raise StateError(f"{target}: the stored plan does not match the matrix")
            state = cls(target, data)
            for run in data["runs"].values():
                if run.get("status") == RUNNING:
                    run["status"] = INTERRUPTED
                    run["error"] = "found running at start, the previous orchestrator died"
                    run["phase"] = None
            data["resumed"] = data.get("resumed", 0) + 1
            state.save()
            return state
        data = {
            "format": FORMAT,
            "matrix": matrix_name,
            "matrix_sha": matrix_sha,
            "seed": seed,
            "created": now if now is not None else time.time(),
            "resumed": 0,
            "plan": plan,
            "runs": {},
        }
        state = cls(target, data)
        state.save()
        return state

    @staticmethod
    def peek(path: str | Path) -> dict[str, Any] | None:
        target = Path(path)
        if not target.exists():
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except ValueError:
            return None

    @property
    def plan(self) -> list[str]:
        return list(self.data["plan"])

    def status(self, run_id: str) -> str | None:
        run = self.data["runs"].get(run_id)
        return run.get("status") if run else None

    def attempts(self, run_id: str) -> int:
        run = self.data["runs"].get(run_id)
        return run.get("attempts", 0) if run else 0

    def pending(self, *, retry_failed: bool = False) -> list[str]:
        return pending_runs(self.data["plan"], self.data["runs"], retry_failed)

    def counts(self) -> dict[str, int]:
        counts = {status: 0 for status in RUN_STATUSES}
        counts["pending"] = 0
        for run_id in self.data["plan"]:
            status = self.status(run_id)
            counts[status if status in RUN_STATUSES else "pending"] += 1
        return counts

    def mark(self, run_id: str, status: str, now: float | None = None, **extra: Any) -> None:
        if run_id not in self.data["plan"]:
            raise StateError(f"unknown run {run_id}")
        moment = now if now is not None else time.time()
        run = self.data["runs"].setdefault(run_id, {"attempts": 0})
        if status == RUNNING:
            run["attempts"] = run.get("attempts", 0) + 1
            run["started"] = moment
            run.pop("error", None)
            run.pop("finished", None)
        else:
            run["finished"] = moment
            run["phase"] = None
        run["status"] = status
        run.update(extra)
        self.save()

    def mark_phase(self, run_id: str, phase: str, now: float | None = None) -> None:
        run = self.data["runs"].setdefault(run_id, {"attempts": 0})
        run["phase"] = phase
        run["phase_since"] = now if now is not None else time.time()
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(self.data, stream, indent=1)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
