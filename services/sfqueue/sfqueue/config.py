from __future__ import annotations

from dataclasses import dataclass

from agri_common.config import ConfigError, Env

SYNC_MODES = ("normal", "full")


@dataclass(frozen=True)
class SFConfig:
    node: str = "node"
    enabled: bool = True
    db_path: str = "sf-queue.db"
    max_messages: int = 100_000
    drain_rate: float = 2000.0
    max_inflight: int = 500
    inflight_timeout_s: float = 30.0
    status_interval_s: float = 5.0
    sqlite_sync: str = "normal"

    @classmethod
    def from_env(cls, env: Env, node: str, enabled: bool) -> "SFConfig":
        return cls(
            node=node,
            enabled=enabled,
            db_path=env.text("SF_DB_PATH", cls.db_path),
            max_messages=env.integer("SF_MAX_MESSAGES", cls.max_messages, 1, 100_000_000),
            drain_rate=env.number("SF_DRAIN_RATE", cls.drain_rate, 0.1, 1_000_000.0),
            max_inflight=env.integer("SF_MAX_INFLIGHT", cls.max_inflight, 1, 1000),
            inflight_timeout_s=env.number("SF_INFLIGHT_TIMEOUT_S", cls.inflight_timeout_s, 0.1, 3600.0),
            status_interval_s=env.number("SF_STATUS_INTERVAL_S", cls.status_interval_s, 0.1, 3600.0),
            sqlite_sync=env.choice("SF_SQLITE_SYNC", SYNC_MODES, cls.sqlite_sync),
        )


__all__ = ["ConfigError", "SFConfig"]
