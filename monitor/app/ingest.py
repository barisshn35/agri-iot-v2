from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any, Callable

from agri_common import schema
from agri_common.schema import InvalidMessage

from .config import BROKERS
from .db import COLUMNS, Database


def _connection_state() -> dict[str, Any]:
    return {"enabled": False, "connected": False, "last_connect": None, "last_disconnect": None, "reconnects": 0}


class IngestStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.accepted: Counter[str] = Counter()
        self.duplicates: Counter[str] = Counter()
        self.rejected: Counter[str] = Counter()
        self.topics: dict[tuple[str, str], dict[str, Any]] = {}
        self.brokers: dict[str, dict[str, Any]] = {b: _connection_state() for b in BROKERS}

    def stored(self, broker: str, inserted: bool) -> None:
        with self._lock:
            (self.accepted if inserted else self.duplicates)[broker] += 1

    def reject(self, code: str) -> None:
        with self._lock:
            self.rejected[code] += 1

    def topic_seen(self, topic_class: str, broker: str, ok: bool, now: float) -> None:
        with self._lock:
            entry = self.topics.setdefault((topic_class, broker), {"ok": 0, "error": 0, "last": None})
            entry["ok" if ok else "error"] += 1
            entry["last"] = now

    def set_broker(self, broker: str, **values: Any) -> None:
        with self._lock:
            self.brokers[broker].update(values)

    def connected(self, broker: str, now: float) -> None:
        with self._lock:
            state = self.brokers[broker]
            if state["last_connect"] is not None:
                state["reconnects"] += 1
            state.update(connected=True, last_connect=now)

    def disconnected(self, broker: str, now: float) -> None:
        with self._lock:
            self.brokers[broker].update(connected=False, last_disconnect=now)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "accepted": {b: self.accepted[b] for b in BROKERS},
                "duplicates": {b: self.duplicates[b] for b in BROKERS},
                "rejected": dict(self.rejected),
                "topics": [
                    {"topic": topic, "broker": broker, **values}
                    for (topic, broker), values in sorted(self.topics.items())
                ],
                "brokers": {b: dict(state) for b, state in self.brokers.items()},
            }


def topic_class(topic: str) -> str:
    parts = topic.split("/")
    if len(parts) == 3 and parts[0] == "agri" and parts[1] in schema.SEGMENT_KIND:
        return f"agri/{parts[1]}/+"
    return "other"


def _row(kind: str, key: str, data: dict[str, Any]) -> dict[str, Any]:
    row = {column: data.get(column) for column in COLUMNS[kind]}
    if kind == "cmd":
        row["device_id"] = key
    elif kind == "results":
        row["latency_ms"] = (data["t_actuator"] - data["t_sensor"]) * 1000.0
        row["ts"] = data["t_sensor"]
    elif kind == "anomaly":
        row["is_anomaly"] = int(data["is_anomaly"])
    elif kind == "power":
        row["tls"] = int(data["tls"])
    return row


def _timestamps(kind: str, data: dict[str, Any]) -> tuple[float, ...]:
    if kind == "results":
        return data["t_sensor"], data["t_decision"], data["t_actuator"]
    return (data["ts"],)


class Ingestor:
    def __init__(self, db: Database, stats: IngestStats, future_tolerance_s: float,
                 clock: Callable[[], float] = time.time):
        self.db = db
        self.stats = stats
        self.future_tolerance_s = future_tolerance_s
        self.clock = clock

    def validate(self, topic: str, payload: bytes, now: float) -> tuple[str, dict[str, Any]]:
        kind, key = schema.split_topic(topic, "agri")
        data = schema.parse(kind, payload)
        if kind == "results":
            owner = data["arch"]
        elif kind == "cmd":
            owner = key
        else:
            owner = schema.message_key(kind, data)
        if owner != key:
            raise InvalidMessage("id_mismatch")
        limit = now + self.future_tolerance_s
        if any(t > limit for t in _timestamps(kind, data)):
            raise InvalidMessage("future_ts")
        if kind == "results" and data["t_actuator"] < data["t_sensor"]:
            raise InvalidMessage("negative_latency")
        return kind, _row(kind, key, data)

    def handle_message(self, topic: str, payload: bytes, broker: str) -> str:
        now = self.clock()
        code = self._store(topic, payload, broker, now)
        self.stats.topic_seen(topic_class(topic), broker, code in ("ok", "duplicate"), now)
        if code not in ("ok", "duplicate"):
            self.stats.reject(code)
        return code

    def _store(self, topic: str, payload: bytes, broker: str, now: float) -> str:
        try:
            kind, row = self.validate(topic, payload, now)
        except InvalidMessage as exc:
            return exc.reason
        try:
            inserted = self.db.insert(kind, row, broker)
        except Exception:
            return "storage_error"
        self.stats.stored(broker, inserted)
        return "ok" if inserted else "duplicate"
