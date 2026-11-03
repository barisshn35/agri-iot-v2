from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]

KNOWN_DIRECTIVES = {
    "per_listener_settings", "allow_anonymous", "password_file", "acl_file",
    "persistence", "persistence_location", "autosave_interval", "persistent_client_expiration",
    "max_inflight_messages", "max_queued_messages", "max_queued_bytes", "queue_qos0_messages",
    "upgrade_outgoing_qos", "max_connections", "max_packet_size", "set_tcp_nodelay",
    "log_dest", "log_type", "connection_messages", "log_timestamp", "log_timestamp_format",
    "listener", "protocol", "tls_version", "cafile", "certfile", "keyfile", "require_certificate",
}
BOOL_DIRECTIVES = {
    "per_listener_settings", "allow_anonymous", "persistence", "queue_qos0_messages",
    "upgrade_outgoing_qos", "set_tcp_nodelay", "connection_messages", "log_timestamp",
    "require_certificate",
}
LISTENER_SCOPED = {"protocol", "tls_version", "cafile", "certfile", "keyfile", "require_certificate", "max_connections"}


@dataclass(frozen=True)
class Line:
    number: int
    key: str
    args: tuple[str, ...]

    @property
    def value(self) -> str:
        return " ".join(self.args)


def parse_conf(text: str) -> list[Line]:
    lines = []
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if stripped:
            key, *args = stripped.split()
            lines.append(Line(number, key, tuple(args)))
    return lines


def values(lines: list[Line], key: str) -> list[str]:
    return [line.value for line in lines if line.key == key]


def one(lines: list[Line], key: str) -> str:
    found = values(lines, key)
    assert len(found) == 1, f"{key}: expected exactly one, got {found}"
    return found[0]


def listeners(lines: list[Line]) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    current = None
    for line in lines:
        if line.key == "listener":
            current = result.setdefault(line.value, {})
        elif line.key in LISTENER_SCOPED:
            assert current is not None, f"{line.key} before any listener"
            current[line.key] = line.value
    return result


def topic_matches(filter_text: str, topic: str) -> bool:
    if topic.startswith("$") and not filter_text.startswith("$"):
        return False
    pattern, levels = filter_text.split("/"), topic.split("/")
    for index, part in enumerate(pattern):
        if part == "#":
            return True
        if index >= len(levels):
            return False
        if part != "+" and part != levels[index]:
            return False
    return len(pattern) == len(levels)


def pattern_covers(pattern: str, filter_text: str) -> bool:
    grant, wanted = pattern.split("/"), filter_text.split("/")
    for index, part in enumerate(grant):
        if part == "#":
            return True
        if index >= len(wanted) or wanted[index] == "#":
            return False
        if part == "+":
            continue
        if wanted[index] == "+" or wanted[index] != part:
            return False
    return len(grant) == len(wanted)


@dataclass
class Acl:
    users: dict[str, list[tuple[str, str]]]

    @classmethod
    def parse(cls, text: str) -> "Acl":
        users: dict[str, list[tuple[str, str]]] = {}
        current = None
        for line in parse_conf(text):
            if line.key == "user":
                current = line.value
                users.setdefault(current, [])
            elif line.key == "topic":
                assert current is not None, "a topic line outside a user block grants anonymous access"
                assert line.args[0] in ("read", "write"), f"line {line.number}: use explicit read or write"
                users[current].append((line.args[0], " ".join(line.args[1:])))
            else:
                raise AssertionError(f"unexpected ACL directive {line.key!r} on line {line.number}")
        return cls(users)

    def _grants(self, user: str, access: str) -> list[str]:
        return [pattern for kind, pattern in self.users.get(user, []) if kind == access]

    def can_publish(self, user: str, topic: str) -> bool:
        return any(topic_matches(pattern, topic) for pattern in self._grants(user, "write"))

    def can_receive(self, user: str, topic: str) -> bool:
        return any(topic_matches(pattern, topic) for pattern in self._grants(user, "read"))

    def can_subscribe(self, user: str, filter_text: str) -> bool:
        return any(pattern_covers(pattern, filter_text) for pattern in self._grants(user, "read"))
