from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from agri_common.config import ConfigError, Env, MqttSettings, load_mqtt

BROKERS = ("fog", "cloud", "hub")
FOG_CLIENT_ID = "monitor-fog"
CLOUD_CLIENT_ID = "monitor-cloud"
HUB_CLIENT_ID = "monitor-hub"
OPEN_BELOW = 30.0
CLOSE_ABOVE = 45.0

__all__ = ["BROKERS", "CLOSE_ABOVE", "ConfigError", "OPEN_BELOW", "Settings", "load_settings"]


@dataclass(frozen=True)
class Settings:
    session_secret: str = field(repr=False)
    db_path: Path
    prometheus_url: str
    scrape_interval_s: int = 5
    cookie_secure: bool = True
    session_hours: int = 8
    retention_days: int = 400
    prometheus_lt_url: str = ""
    stale_after_s: int = 60
    future_ts_tolerance_s: int = 300
    lockout_attempts: int = 5
    lockout_seconds: int = 300
    energy_max_gap_s: int = 120
    static_dir: Path = field(default_factory=lambda: Path(__file__).parent / "static")
    locales_dir: Path = field(default_factory=lambda: Path(__file__).resolve().parent.parent / "locales")
    fog: MqttSettings | None = None
    cloud: MqttSettings | None = None
    hub: MqttSettings | None = None
    state_dir: Path = Path("/experiments/state")
    run_data_dir: Path = Path("/experiments/data")
    analysis_dir: Path = Path("/analysis")
    state_poll_s: float = 2.0
    state_stale_s: int = 30
    internal_bind: str = "0.0.0.0"
    internal_port: int = 8081
    start_background: bool = True

    def broker(self, name: str) -> MqttSettings | None:
        return {"fog": self.fog, "cloud": self.cloud, "hub": self.hub}[name]


def _load_broker(env: Env, prefix: str, client_id: str, tls_default: bool) -> MqttSettings | None:
    if env.text(f"{prefix}HOST") is None:
        return None
    settings = load_mqtt(env, prefix, client_id, tls_default=tls_default)
    if not settings.user:
        raise ConfigError(f"{prefix}USER and {prefix}PASSWORD are required when {prefix}HOST is set")
    if settings.tls and settings.ca_file and not os.path.isfile(settings.ca_file):
        raise ConfigError(f"{prefix}CA_FILE {settings.ca_file} not found")
    return replace(settings, clean_session=True)


def load_settings(values=None) -> Settings:
    env = Env(values)
    session_secret = env.required("SESSION_SECRET")
    if len(session_secret) < 32:
        raise ConfigError("SESSION_SECRET must be at least 32 characters")
    defaults = Settings(session_secret="", db_path=Path("."), prometheus_url="")
    static_dir = env.text("STATIC_DIR")
    locales_dir = env.text("LOCALES_DIR")
    return Settings(
        session_secret=session_secret,
        db_path=Path(env.text("DB_PATH", "monitor.db")),
        prometheus_url=env.text("PROMETHEUS_URL", "http://prometheus:9090").rstrip("/"),
        scrape_interval_s=env.integer("SCRAPE_INTERVAL", 5, 1, 300),
        cookie_secure=env.flag("COOKIE_SECURE", True),
        session_hours=env.integer("SESSION_HOURS", 8, 1, 72),
        retention_days=env.integer("RETENTION_DAYS", 400, 1, 3650),
        prometheus_lt_url=env.text("PROMETHEUS_LT_URL", "").rstrip("/"),
        stale_after_s=env.integer("STALE_AFTER", 60, 5, 3600),
        future_ts_tolerance_s=env.integer("FUTURE_TS_TOLERANCE", 300, 0, 3600),
        lockout_attempts=env.integer("LOCKOUT_ATTEMPTS", 5, 1, 100),
        lockout_seconds=env.integer("LOCKOUT_SECONDS", 300, 1, 86400),
        energy_max_gap_s=env.integer("ENERGY_MAX_GAP", 120, 1, 86400),
        static_dir=Path(static_dir) if static_dir else defaults.static_dir,
        locales_dir=Path(locales_dir) if locales_dir else defaults.locales_dir,
        fog=_load_broker(env, "FOG_MQTT_", FOG_CLIENT_ID, False),
        cloud=_load_broker(env, "CLOUD_MQTT_", CLOUD_CLIENT_ID, True),
        hub=_load_broker(env, "HUB_MQTT_", HUB_CLIENT_ID, False),
        state_dir=Path(env.text("EXPERIMENT_STATE_DIR", str(defaults.state_dir))),
        run_data_dir=Path(env.text("RUN_DATA_DIR", str(defaults.run_data_dir))),
        analysis_dir=Path(env.text("ANALYSIS_OUTPUT_DIR", str(defaults.analysis_dir))),
        state_poll_s=env.number("STATE_POLL_S", 2.0, 0.5, 30.0),
        state_stale_s=env.integer("STATE_STALE_S", 30, 5, 3600),
        internal_bind=env.text("INTERNAL_BIND", "0.0.0.0"),
        internal_port=env.integer("INTERNAL_PORT", 8081, 0, 65535),
    )
