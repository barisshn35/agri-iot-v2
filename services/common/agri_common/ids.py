from __future__ import annotations

import fnmatch
import uuid

from .schema import ID_PATTERN, MSG_ID_PATTERN

VIRTUAL_PREFIX = "vs"


def new_msg_id() -> str:
    return uuid.uuid4().hex


def reading_msg_id(run_id: str, device_id: str, seq: int) -> str:
    msg_id = f"{run_id}.{device_id}.{seq}"
    if not MSG_ID_PATTERN.fullmatch(msg_id):
        raise ValueError(f"invalid msg_id {msg_id!r}")
    return msg_id


def virtual_device_id(edge_id: str, number: int) -> str:
    return f"{VIRTUAL_PREFIX}-{edge_id}-{number:04d}"


def edge_of_virtual_device(device_id: str) -> str | None:
    head, _, tail = device_id.rpartition("-")
    if not head.startswith(f"{VIRTUAL_PREFIX}-") or not tail.isdigit():
        return None
    edge = head[len(VIRTUAL_PREFIX) + 1 :]
    return edge if ID_PATTERN.fullmatch(edge) else None


class DeviceFilter:
    def __init__(self, patterns: tuple[str, ...] = ("*",)):
        self.patterns = patterns

    @classmethod
    def parse(cls, text: str) -> "DeviceFilter":
        patterns = tuple(p.strip() for p in text.split(",") if p.strip())
        if not patterns:
            raise ValueError("DEVICE_FILTER has no pattern")
        return cls(patterns)

    def allows(self, device_id: str) -> bool:
        return any(fnmatch.fnmatchcase(device_id, pattern) for pattern in self.patterns)
