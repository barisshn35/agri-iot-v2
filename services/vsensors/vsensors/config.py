from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Mapping

from agri_common import config as common
from agri_common.config import ConfigError, Env, MqttSettings

METRICS_PORT = 9109
MODES = ("synthetic", "dataset", "replay")
DEFAULT_TIME_SCALE = {"synthetic": 60.0, "dataset": 60.0, "replay": 1.0}
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,39}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass
class Settings:
    placement: str
    edge_id: str
    mqtt: MqttSettings | None = None
    devices: int = 10
    interval_s: float = 5.0
    mode: str = "synthetic"
    seed: int = 42
    anomaly_rate: float = 0.0
    duration_s: float = 0.0
    run_id: str = "run"
    time_scale: float = 60.0
    sim_start_hour: float = 6.0
    jitter: float = 0.05
    rate_skew: float = 0.02
    dataset_path: str = "scan.csv"
    scan_start: str | None = None
    scan_end: str | None = None
    replay_path: str = "esp32.csv"
    replay_device: str = ""
    labels_path: str = "labels.csv"
    ack_delay_ms: float = 0.0
    metrics_port: int = METRICS_PORT

    @property
    def raw_prefix(self) -> str:
        return f"raw/agri/{self.edge_id}"


def _date(env: Env, name: str) -> str | None:
    value = env.text(name)
    if value is not None and not _DATE.fullmatch(value):
        raise ConfigError(f"{name} must be YYYY-MM-DD, got {value!r}")
    return value


def load_settings(values: Mapping[str, str] | None = None) -> Settings:
    env = Env(values)
    placement = common.load_placement(env)
    edge_id = common.load_edge_id(env, required=True)
    mode = env.choice("VSENSORS_MODE", MODES, "synthetic")
    run_id = env.text("RUN_ID", f"{edge_id}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
    if not _RUN_ID.fullmatch(run_id):
        raise ConfigError(f"RUN_ID must be letters, digits, '_', ':' or '-', at most 40, got {run_id!r}")
    return Settings(
        placement=placement,
        edge_id=edge_id,
        mqtt=common.load_mqtt(env, "MQTT_", f"vsensors-{edge_id}"),
        devices=env.integer("DEVICES", 10, 0, 100_000),
        interval_s=env.number("SENSOR_INTERVAL_S", 5.0, 1.0, 5.0),
        mode=mode,
        seed=env.integer("SEED", 42, 0, 2**63 - 1),
        anomaly_rate=env.number("ANOMALY_RATE", 0.0, 0.0, 0.99),
        duration_s=env.number("DURATION_S", 0.0, 0.0, 10_000_000.0),
        run_id=run_id,
        time_scale=env.number("TIME_SCALE", DEFAULT_TIME_SCALE[mode], 0.001, 1_000_000.0),
        sim_start_hour=env.number("SIM_START_HOUR", 6.0, 0.0, 24.0),
        jitter=env.number("JITTER", 0.05, 0.0, 0.49),
        rate_skew=env.number("RATE_SKEW", 0.02, 0.0, 0.49),
        dataset_path=env.text("DATASET_PATH", "scan.csv"),
        scan_start=_date(env, "SCAN_START"),
        scan_end=_date(env, "SCAN_END"),
        replay_path=env.text("REPLAY_PATH", "esp32.csv"),
        replay_device=env.text("REPLAY_DEVICE", ""),
        labels_path=env.text("LABELS_PATH", "labels.csv"),
        ack_delay_ms=env.number("ACK_DELAY_MS", 0.0, 0.0, 60_000.0),
        metrics_port=env.integer("METRICS_PORT", METRICS_PORT, 0, 65535),
    )


__all__ = ["ConfigError", "DEFAULT_TIME_SCALE", "MODES", "Settings", "load_settings"]
