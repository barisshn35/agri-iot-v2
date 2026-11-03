from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping

from agri_common import config as common
from agri_common.config import ConfigError, Env, MqttSettings
from agri_common.ids import DeviceFilter
from sfqueue import SFConfig

METRICS_PORT = 9110
PUBLISHERS = ("auto", "sf_queue", "direct")
RAW_ROOT = "raw/agri"
ANY_EDGE_PREFIX = f"{RAW_ROOT}/+"
_RAW_PREFIX = re.compile(r"raw/agri(/([A-Za-z0-9_-]+|\+))?")


@dataclass(frozen=True)
class Config:
    placement: str
    node_id: str
    raw_prefix: str
    publisher: str
    mqtt: MqttSettings
    upstream: MqttSettings | None
    sf: SFConfig
    device_filter: DeviceFilter = DeviceFilter()
    max_payload_bytes: int = 4096
    future_tolerance_s: float = 300.0
    dedup_size: int = 100_000
    metrics_port: int = METRICS_PORT


def resolve_publisher(requested: str) -> str:
    return "direct" if requested == "direct" else "sf_queue"


def _raw_prefix(env: Env, placement: str, edge_id: str | None) -> str:
    explicit = env.text("RAW_PREFIX")
    if explicit is not None:
        if not _RAW_PREFIX.fullmatch(explicit):
            raise ConfigError(f"RAW_PREFIX must be raw/agri, raw/agri/<EDGE_ID> or raw/agri/+, got {explicit!r}")
        prefix = explicit
    elif edge_id:
        prefix = f"{RAW_ROOT}/{edge_id}"
    else:
        prefix = ANY_EDGE_PREFIX
    if placement == "edge" and prefix == ANY_EDGE_PREFIX:
        raise ConfigError("PLACEMENT=edge needs EDGE_ID or a fixed RAW_PREFIX: each Edge gateway serves only its own devices")
    return prefix


def load_config(values: Mapping[str, str] | None = None) -> Config:
    env = Env(values)
    placement = common.load_placement(env)
    edge_id = common.load_edge_id(env)
    node_id = common.load_node_id(env, edge_id or placement)
    publisher = resolve_publisher(env.choice("GATEWAY_PUBLISHER", PUBLISHERS, "auto"))
    upstream = None
    if placement == "cloud":
        upstream = common.load_mqtt(env, "UPSTREAM_MQTT_", f"gateway-{node_id}-up", tls_default=True)
    return Config(
        placement=placement,
        node_id=node_id,
        raw_prefix=_raw_prefix(env, placement, edge_id),
        publisher=publisher,
        mqtt=common.load_mqtt(env, "MQTT_", f"gateway-{node_id}"),
        upstream=upstream,
        sf=SFConfig.from_env(env, f"gateway-{node_id}", publisher == "sf_queue"),
        device_filter=common.load_device_filter(env, edge_id),
        max_payload_bytes=env.integer("MAX_PAYLOAD_BYTES", 4096, 64, 262_144),
        future_tolerance_s=env.number("FUTURE_TOLERANCE_S", 300.0, 0.0, 86_400.0),
        dedup_size=env.integer("DEDUP_SIZE", 100_000, 1, 10_000_000),
        metrics_port=env.integer("METRICS_PORT", METRICS_PORT, 0, 65535),
    )


__all__ = ["Config", "ConfigError", "RAW_ROOT", "load_config", "resolve_publisher"]
