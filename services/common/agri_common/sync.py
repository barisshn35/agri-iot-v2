from __future__ import annotations

import hashlib
import json
import math
import threading
from dataclasses import dataclass, field
from typing import Any, Mapping

from .config import Env
from .schema import ID_PATTERN, MSG_ID_PATTERN, InvalidMessage
from .timeutil import to_ts

ROOT = "sync"
KINDS = ("event", "summary")
EVENT_TYPES = ("result", "anomaly")
TOPIC_FILTERS = tuple(f"{ROOT}/{kind}/+" for kind in KINDS)
SYNC_PLACEMENTS = ("edge", "fog")
SENSOR_FIELDS = ("soil_moisture", "temp_c", "humidity", "soil_moisture_30", "soil_temp_c", "pressure_hpa", "lux", "rain")
DEFAULT_SUMMARY_S = 60
MAX_PAYLOAD_BYTES = 8192


@dataclass(frozen=True)
class SyncSettings:
    requested: bool = False
    summary_s: int = DEFAULT_SUMMARY_S
    placement: str = ""

    @property
    def active(self) -> bool:
        return self.requested and self.placement in SYNC_PLACEMENTS


def load_sync(env: Env, placement: str) -> SyncSettings:
    return SyncSettings(
        requested=env.choice("UPSTREAM_SYNC", ("on", "off"), "off") == "on",
        summary_s=env.integer("SYNC_SUMMARY_S", DEFAULT_SUMMARY_S, 1, 86_400),
        placement=placement,
    )


def forwarder_client_id(node_id: str) -> str:
    return f"gateway-{node_id}-sync"


def topic(kind: str, device_id: str) -> str:
    return f"{ROOT}/{kind}/{device_id}"


def split_topic(text: str) -> tuple[str, str]:
    parts = text.split("/")
    if len(parts) != 3 or parts[0] != ROOT or parts[1] not in KINDS or not ID_PATTERN.fullmatch(parts[2]):
        raise InvalidMessage("bad_topic")
    return parts[1], parts[2]


def _bounded_id(text: str) -> str:
    if MSG_ID_PATTERN.fullmatch(text):
        return text
    return "h." + hashlib.sha256(text.encode()).hexdigest()


def event_id(event: str, msg_id: str) -> str:
    return _bounded_id(f"{event}.{msg_id}")


def summary_id(node: str, device_id: str, window_start: float) -> str:
    return _bounded_id(f"summary.{node}.{device_id}.{int(window_start)}")


def encode(message: Mapping[str, Any]) -> bytes:
    return json.dumps(message, separators=(",", ":"), allow_nan=False, sort_keys=True).encode()


def parse(kind: str, device_id: str, payload: bytes, max_bytes: int = MAX_PAYLOAD_BYTES) -> dict[str, Any]:
    if len(payload) > max_bytes:
        raise InvalidMessage("too_large")
    try:
        message = json.loads(payload)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise InvalidMessage("bad_json") from None
    if not isinstance(message, dict):
        raise InvalidMessage("not_object")
    sync_id = message.get("sync_id")
    if not isinstance(sync_id, str) or not MSG_ID_PATTERN.fullmatch(sync_id):
        raise InvalidMessage("missing_field")
    if message.get("kind") != kind or message.get("device_id") != device_id:
        raise InvalidMessage("id_mismatch")
    return message


def result_event(node: str, arch: str, device_id: str, result: Mapping[str, Any], action: str) -> dict[str, Any]:
    return {
        "kind": "event",
        "event": "result",
        "sync_id": event_id("result", result["msg_id"]),
        "msg_id": result["msg_id"],
        "device_id": device_id,
        "arch": arch,
        "node": node,
        "action": action,
        "profile": result["profile"],
        "devices": result["devices"],
        "t_sensor": result["t_sensor"],
        "t_decision": result["t_decision"],
        "t_actuator": result["t_actuator"],
    }


def anomaly_event(node: str, anomaly: Mapping[str, Any], t_sensor: float) -> dict[str, Any]:
    return {
        "kind": "event",
        "event": "anomaly",
        "sync_id": event_id("anomaly", anomaly["msg_id"]),
        "msg_id": anomaly["msg_id"],
        "device_id": anomaly["device_id"],
        "arch": anomaly["arch"],
        "node": node,
        "t_sensor": t_sensor,
        "ts": anomaly["ts"],
        "score": anomaly["score"],
        "is_anomaly": anomaly["is_anomaly"],
    }


@dataclass
class _Stats:
    count: int = 0
    total: float = 0.0
    low: float = math.inf
    high: float = -math.inf

    def add(self, value: float) -> None:
        self.count += 1
        self.total += value
        self.low = min(self.low, value)
        self.high = max(self.high, value)

    def as_dict(self) -> dict[str, Any]:
        return {"count": self.count, "min": self.low, "mean": round(self.total / self.count, 6), "max": self.high}


@dataclass
class _Window:
    count: int = 0
    anomalies: int = 0
    fields: dict[str, _Stats] = field(default_factory=dict)


class SummaryWindows:
    def __init__(self, node: str, arch: str, window_s: int):
        self.node = node
        self.arch = arch
        self.window_s = window_s
        self._windows: dict[tuple[int, str], _Window] = {}
        self._actuator: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def index(self, now: float) -> int:
        return int(math.floor(now / self.window_s))

    def _window(self, now: float, device_id: str) -> _Window:
        key = (self.index(now), device_id)
        window = self._windows.get(key)
        if window is None:
            window = self._windows[key] = _Window()
        return window

    def add_reading(self, reading: Mapping[str, Any], now: float) -> None:
        with self._lock:
            window = self._window(now, reading["device_id"])
            window.count += 1
            for name in SENSOR_FIELDS:
                value = reading.get(name)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    window.fields.setdefault(name, _Stats()).add(float(value))

    def add_anomaly(self, device_id: str, now: float) -> None:
        with self._lock:
            key = (self.index(now), device_id)
            window = self._windows.get(key)
            if window is not None:
                window.anomalies += 1

    def set_actuator(self, device_id: str, action: str, ts: float) -> None:
        with self._lock:
            known = self._actuator.get(device_id)
            if known is None or ts >= known[0]:
                self._actuator[device_id] = (ts, "open" if action == "open" else "closed")

    def due(self, now: float) -> list[dict[str, Any]]:
        current = self.index(now)
        with self._lock:
            closed = sorted(key for key in self._windows if key[0] < current)
            windows = [(key, self._windows.pop(key)) for key in closed]
            actuator = dict(self._actuator)
        return [self._summary(index, device_id, window, actuator.get(device_id)) for (index, device_id), window in windows]

    def _summary(self, index: int, device_id: str, window: _Window, actuator: tuple[float, str] | None) -> dict[str, Any]:
        start = index * self.window_s
        return {
            "kind": "summary",
            "sync_id": summary_id(self.node, device_id, start),
            "device_id": device_id,
            "arch": self.arch,
            "node": self.node,
            "window_start": to_ts(start),
            "window_end": to_ts(start + self.window_s),
            "count": window.count,
            "anomalies": window.anomalies,
            "fields": {name: stats.as_dict() for name, stats in sorted(window.fields.items())},
            "actuator_state": actuator[1] if actuator else None,
        }


__all__ = [
    "DEFAULT_SUMMARY_S",
    "EVENT_TYPES",
    "KINDS",
    "ROOT",
    "SENSOR_FIELDS",
    "SYNC_PLACEMENTS",
    "SummaryWindows",
    "SyncSettings",
    "TOPIC_FILTERS",
    "anomaly_event",
    "encode",
    "event_id",
    "load_sync",
    "parse",
    "result_event",
    "split_topic",
    "summary_id",
    "topic",
]
