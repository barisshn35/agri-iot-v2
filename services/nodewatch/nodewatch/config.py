from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Mapping

from agri_common import config as common
from agri_common.config import ConfigError, Env, MqttSettings

METRICS_PORT = 9112
DEFAULT_TARGETS = "n1,n2"
DEFAULT_INTERVAL_S = 10.0
DEFAULT_MISSED = 3
_TARGET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")


@dataclass(frozen=True)
class Config:
    node_id: str
    targets: tuple[str, ...]
    interval_s: float
    missed: int
    mqtt: MqttSettings
    metrics_port: int = METRICS_PORT

    @property
    def lost_after_s(self) -> float:
        return self.interval_s * self.missed


def _targets(env: Env) -> tuple[str, ...]:
    names = [name.strip() for name in env.text("NODEWATCH_TARGETS", DEFAULT_TARGETS).split(",") if name.strip()]
    if not names:
        raise ConfigError("NODEWATCH_TARGETS has no node")
    for name in names:
        if not _TARGET.fullmatch(name):
            raise ConfigError(f"NODEWATCH_TARGETS has a bad node name {name!r}")
    if len(set(names)) != len(names):
        raise ConfigError("NODEWATCH_TARGETS has a repeated node")
    return tuple(names)


def load_config(values: Mapping[str, str] | None = None) -> Config:
    env = Env(values)
    node_id = common.load_node_id(env, "hub")
    mqtt = common.load_mqtt(env, "MQTT_", f"nodewatch-{node_id}")
    return Config(
        node_id=node_id,
        targets=_targets(env),
        interval_s=env.number("NODEWATCH_INTERVAL_S", DEFAULT_INTERVAL_S, 0.1, 3600.0),
        missed=env.integer("NODEWATCH_MISSED", DEFAULT_MISSED, 1, 1000),
        mqtt=replace(mqtt, clean_session=True),
        metrics_port=env.integer("METRICS_PORT", METRICS_PORT, 0, 65535),
    )
