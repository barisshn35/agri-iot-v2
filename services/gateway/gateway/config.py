from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Mapping

from agri_common import config as common
from agri_common.config import ConfigError, Env, MqttSettings
from agri_common.ids import DeviceFilter
from agri_common.sync import SyncSettings, forwarder_client_id, load_sync
from sfqueue import SFConfig

METRICS_PORT = 9110
PUBLISHERS = ("auto", "sf_queue", "direct")
ROUTE = "route"
SYNC_FORWARD = "sync_forward"
SYNC_DB_NAME = "sync-gateway.db"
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
    role: str = ROUTE
    sync: SyncSettings = SyncSettings()
    sync_upstream: MqttSettings | None = None
    sync_sf: SFConfig | None = None

    @property
    def routes(self) -> bool:
        return self.role == ROUTE

    @property
    def forwards_sync(self) -> bool:
        return self.sync_upstream is not None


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


def _sync_db_path(env: Env, sf: SFConfig) -> str:
    return env.text("SYNC_SF_DB_PATH", os.path.join(os.path.dirname(sf.db_path), SYNC_DB_NAME))


def load_config(values: Mapping[str, str] | None = None) -> Config:
    env = Env(values)
    placement = common.load_placement(env)
    edge_id = common.load_edge_id(env)
    node_id = common.load_node_id(env, edge_id or placement)
    publisher = resolve_publisher(env.choice("GATEWAY_PUBLISHER", PUBLISHERS, "auto"))
    upstream = None
    if placement == "cloud":
        upstream = common.load_mqtt(env, "UPSTREAM_MQTT_", f"gateway-{node_id}-up", tls_default=True)
    sync = load_sync(env, placement)
    sync_forward = env.flag("SYNC_FORWARD", False)
    role = SYNC_FORWARD if placement == "edge" and sync_forward else ROUTE
    sf = SFConfig.from_env(env, f"gateway-{node_id}", publisher == "sf_queue")
    sync_upstream = None
    sync_sf = None
    if sync.active and sync_forward:
        sync_upstream = common.load_mqtt(env, "UPSTREAM_MQTT_", forwarder_client_id(node_id), tls_default=True)
        sync_sf = SFConfig(
            node=forwarder_client_id(node_id),
            enabled=sf.enabled,
            db_path=_sync_db_path(env, sf),
            max_messages=sf.max_messages,
            drain_rate=sf.drain_rate,
            max_inflight=sf.max_inflight,
            inflight_timeout_s=sf.inflight_timeout_s,
            status_interval_s=sf.status_interval_s,
            sqlite_sync=sf.sqlite_sync,
        )
    return Config(
        placement=placement,
        node_id=node_id,
        raw_prefix=_raw_prefix(env, placement, edge_id) if role == ROUTE else ANY_EDGE_PREFIX,
        publisher=publisher,
        mqtt=common.load_mqtt(env, "MQTT_", f"gateway-{node_id}"),
        upstream=upstream,
        sf=sf,
        device_filter=common.load_device_filter(env, edge_id),
        max_payload_bytes=env.integer("MAX_PAYLOAD_BYTES", 4096, 64, 262_144),
        future_tolerance_s=env.number("FUTURE_TOLERANCE_S", 300.0, 0.0, 86_400.0),
        dedup_size=env.integer("DEDUP_SIZE", 100_000, 1, 10_000_000),
        metrics_port=env.integer("METRICS_PORT", METRICS_PORT, 0, 65535),
        role=role,
        sync=sync,
        sync_upstream=sync_upstream,
        sync_sf=sync_sf,
    )


__all__ = ["Config", "ConfigError", "RAW_ROOT", "ROUTE", "SYNC_FORWARD", "load_config", "resolve_publisher"]
