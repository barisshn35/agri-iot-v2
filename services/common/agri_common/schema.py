from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import fastjsonschema

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
KINDS = ("sensor", "actuator", "anomaly", "power", "status", "results", "cmd")
TOPIC_SEGMENT = {
    "sensor": "sensors",
    "actuator": "actuator",
    "anomaly": "anomaly",
    "power": "power",
    "status": "status",
    "results": "results",
    "cmd": "cmd",
}
SEGMENT_KIND = {segment: kind for kind, segment in TOPIC_SEGMENT.items()}
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
MSG_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
DEFAULT_MAX_PAYLOAD = 16 * 1024

_validators: dict[str, Any] = {}


class InvalidMessage(ValueError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def load_schema(kind: str) -> dict[str, Any]:
    return json.loads((SCHEMA_DIR / f"{kind}.json").read_text(encoding="utf-8"))


def _validator(kind: str):
    validator = _validators.get(kind)
    if validator is None:
        validator = _validators[kind] = fastjsonschema.compile(load_schema(kind))
    return validator


def _reject_constant(name: str) -> None:
    raise ValueError(name)


def _reason(exc: fastjsonschema.JsonSchemaValueException) -> str:
    if exc.rule in ("required", "anyOf"):
        return "missing_field"
    if exc.rule == "additionalProperties":
        return "unknown_field"
    return "bad_field"


def validate(kind: str, data: Any) -> dict[str, Any]:
    try:
        return _validator(kind)(data)
    except fastjsonschema.JsonSchemaValueException as exc:
        raise InvalidMessage(_reason(exc), exc.message) from None


def decode(payload: bytes | bytearray | str, max_bytes: int = DEFAULT_MAX_PAYLOAD) -> dict[str, Any]:
    if len(payload) > max_bytes:
        raise InvalidMessage("too_large")
    try:
        data = json.loads(payload, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise InvalidMessage("bad_json") from None
    if not isinstance(data, dict):
        raise InvalidMessage("not_object")
    return data


def parse(kind: str, payload: bytes | bytearray | str, max_bytes: int = DEFAULT_MAX_PAYLOAD) -> dict[str, Any]:
    return validate(kind, decode(payload, max_bytes))


def encode(kind: str, data: dict[str, Any]) -> bytes:
    validate(kind, data)
    return json.dumps(data, separators=(",", ":"), allow_nan=False).encode()


def split_topic(topic: str, prefix: str) -> tuple[str, str]:
    prefix_parts = prefix.split("/")
    parts = topic.split("/")
    if len(parts) != len(prefix_parts) + 2 or parts[: len(prefix_parts)] != prefix_parts:
        raise InvalidMessage("bad_topic")
    kind = SEGMENT_KIND.get(parts[-2])
    if kind is None or not ID_PATTERN.fullmatch(parts[-1]):
        raise InvalidMessage("bad_topic")
    return kind, parts[-1]


def topic_for(kind: str, key: str, prefix: str = "agri") -> str:
    return f"{prefix}/{TOPIC_SEGMENT[kind]}/{key}"


def message_key(kind: str, data: dict[str, Any]) -> str:
    return data["node"] if kind == "status" else data["device_id"]
