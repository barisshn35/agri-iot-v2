from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Mapping

from .ids import DeviceFilter

PLACEMENTS = ("edge", "fog", "cloud")
PROFILE_ALIASES = {"bad": "poor"}
RECONNECT_MIN_S = 1
RECONNECT_MAX_S = 60
DEFAULT_KEEPALIVE_S = 15
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_PROFILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


class ConfigError(ValueError):
    pass


class Env:
    def __init__(self, values: Mapping[str, str] | None = None):
        self.values = os.environ if values is None else values

    def text(self, name: str, default: str | None = None) -> str | None:
        value = self.values.get(name)
        if value is None or value.strip() == "":
            return default
        return value.strip()

    def required(self, name: str) -> str:
        value = self.text(name)
        if value is None:
            raise ConfigError(f"{name} is required")
        return value

    def integer(self, name: str, default: int, low: int, high: int) -> int:
        raw = self.text(name)
        if raw is None:
            return default
        try:
            value = int(raw)
        except ValueError:
            raise ConfigError(f"{name} must be an integer, got {raw!r}") from None
        if not low <= value <= high:
            raise ConfigError(f"{name} must be between {low} and {high}, got {value}")
        return value

    def number(self, name: str, default: float, low: float, high: float) -> float:
        raw = self.text(name)
        if raw is None:
            return default
        try:
            value = float(raw)
        except ValueError:
            raise ConfigError(f"{name} must be a number, got {raw!r}") from None
        if not low <= value <= high:
            raise ConfigError(f"{name} must be between {low} and {high}, got {raw}")
        return value

    def flag(self, name: str, default: bool) -> bool:
        raw = self.text(name)
        if raw is None:
            return default
        lowered = raw.lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
        raise ConfigError(f"{name} must be on or off, got {raw!r}")

    def choice(self, name: str, choices: tuple[str, ...], default: str | None = None) -> str:
        raw = self.text(name, default)
        if raw is None:
            raise ConfigError(f"{name} is required, one of {'|'.join(choices)}")
        lowered = raw.lower()
        if lowered not in choices:
            raise ConfigError(f"{name} must be one of {'|'.join(choices)}, got {raw!r}")
        return lowered


@dataclass(frozen=True)
class MqttSettings:
    host: str
    port: int = 1883
    user: str | None = None
    password: str | None = field(default=None, repr=False)
    tls: bool = False
    ca_file: str | None = None
    client_id: str = ""
    clean_session: bool = False
    keepalive_s: int = DEFAULT_KEEPALIVE_S


def load_mqtt(env: Env, prefix: str, client_id: str, tls_default: bool = False) -> MqttSettings:
    host = env.required(f"{prefix}HOST")
    user = env.text(f"{prefix}USER")
    password = env.text(f"{prefix}PASSWORD")
    if bool(user) != bool(password):
        raise ConfigError(f"{prefix}USER and {prefix}PASSWORD must be set together")
    tls = env.flag(f"{prefix}TLS", tls_default)
    return MqttSettings(
        host=host,
        port=env.integer(f"{prefix}PORT", 8883 if tls else 1883, 1, 65535),
        user=user,
        password=password,
        tls=tls,
        ca_file=env.text(f"{prefix}CA_FILE"),
        client_id=client_id,
        keepalive_s=env.integer("MQTT_KEEPALIVE_S", DEFAULT_KEEPALIVE_S, 5, 3600),
    )


def load_placement(env: Env) -> str:
    return env.choice("PLACEMENT", PLACEMENTS)


def load_edge_id(env: Env, required: bool = False) -> str | None:
    edge_id = env.required("EDGE_ID") if required else env.text("EDGE_ID")
    if edge_id is not None and not _NAME.fullmatch(edge_id):
        raise ConfigError(f"EDGE_ID must be letters, digits, '-' or '_', at most 32, got {edge_id!r}")
    return edge_id


def load_node_id(env: Env, default: str) -> str:
    node_id = env.text("NODE_ID", default)
    if not _NAME.fullmatch(node_id):
        raise ConfigError(f"NODE_ID must be letters, digits, '-' or '_', at most 32, got {node_id!r}")
    return node_id


def load_device_filter(env: Env, edge_id: str | None) -> DeviceFilter:
    default = f"vs-{edge_id}-*" if edge_id else "*"
    try:
        return DeviceFilter.parse(env.text("DEVICE_FILTER", default))
    except ValueError as exc:
        raise ConfigError(str(exc)) from None


def load_profile(env: Env) -> str:
    profile = env.text("NET_PROFILE", "clear").lower()
    profile = PROFILE_ALIASES.get(profile, profile)
    if not _PROFILE.fullmatch(profile):
        raise ConfigError(f"invalid NET_PROFILE {profile!r}")
    return profile


def setup_logging(env: Env) -> None:
    level = env.choice("LOG_LEVEL", ("debug", "info", "warning", "error"), "info").upper()
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("paho").setLevel(logging.WARNING)
