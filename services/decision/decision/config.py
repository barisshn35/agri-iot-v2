from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from agri_common import config as common
from agri_common.config import ConfigError, Env, MqttSettings
from agri_common.ids import DeviceFilter
from agri_common.sync import SyncSettings, load_sync
from sfqueue import SFConfig

METRICS_PORT = 9108
STORE_AND_FORWARD = ("on", "off")
ANOMALY_MODES = ("thread", "process")


@dataclass(frozen=True)
class RuleConfig:
    open_below: float = 30.0
    close_above: float = 45.0
    min_open_s: float = 60.0
    min_closed_s: float = 60.0


@dataclass(frozen=True)
class AnomalyConfig:
    window: int = 120
    min_train: int = 60
    retrain_every: int = 60
    contamination: float = 0.02
    n_estimators: int = 100
    seed: int = 42


@dataclass(frozen=True)
class Config:
    placement: str
    node_id: str
    mqtt: MqttSettings
    sf: SFConfig
    device_filter: DeviceFilter = DeviceFilter()
    ack_timeout_s: float = 30.0
    profile: str = "clear"
    experiment_devices: int = 0
    dedup_size: int = 100_000
    anomaly_queue_size: int = 1000
    anomaly_mode: str = "thread"
    metrics_port: int = METRICS_PORT
    sync: SyncSettings = SyncSettings()

    @property
    def store_and_forward(self) -> str:
        return "on" if self.sf.enabled else "off"


def load_config(values: Mapping[str, str] | None = None) -> Config:
    env = Env(values)
    placement = common.load_placement(env)
    edge_id = common.load_edge_id(env)
    node_id = common.load_node_id(env, edge_id or placement)
    enabled = env.choice("DECISION_STORE_AND_FORWARD", STORE_AND_FORWARD, "on") == "on"
    return Config(
        placement=placement,
        node_id=node_id,
        mqtt=common.load_mqtt(env, "MQTT_", f"decision-{node_id}"),
        sf=SFConfig.from_env(env, f"decision-{node_id}", enabled),
        device_filter=common.load_device_filter(env, edge_id),
        ack_timeout_s=env.number("ACK_TIMEOUT_S", 30.0, 0.1, 3600.0),
        profile=common.load_profile(env),
        experiment_devices=env.integer("EXPERIMENT_DEVICES", 0, 0, 1_000_000),
        dedup_size=env.integer("DEDUP_SIZE", 100_000, 1, 10_000_000),
        anomaly_queue_size=env.integer("ANOMALY_QUEUE_SIZE", 1000, 1, 1_000_000),
        anomaly_mode=env.choice("ANOMALY_MODE", ANOMALY_MODES, "thread"),
        metrics_port=env.integer("METRICS_PORT", METRICS_PORT, 0, 65535),
        sync=load_sync(env, placement),
    )


__all__ = ["ANOMALY_MODES", "AnomalyConfig", "Config", "ConfigError", "RuleConfig", "load_config"]
