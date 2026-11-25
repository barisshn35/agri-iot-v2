from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SENSOR_TABLE = """
CREATE TABLE IF NOT EXISTS sensor_readings (
    msg_id           TEXT NOT NULL,
    device_id        TEXT NOT NULL,
    arch             TEXT NOT NULL,
    ts               REAL NOT NULL,
    soil_moisture    REAL,
    temp_c           REAL,
    humidity         REAL,
    source           TEXT NOT NULL,
    soil_moisture_30 REAL,
    soil_temp_c      REAL,
    pressure_hpa     REAL,
    lux              REAL,
    rain             REAL,
    sensor_faults    TEXT,
    stimulus         INTEGER,
    probe_moisture   REAL,
    broker           TEXT NOT NULL,
    UNIQUE (device_id, msg_id)
);
"""
SENSOR_TABLE_COLUMNS = ("msg_id, device_id, arch, ts, soil_moisture, temp_c, humidity, source, "
                        "soil_moisture_30, soil_temp_c, pressure_hpa, lux, rain, broker")
OPTIONAL_READING_COLUMNS = ("soil_moisture", "temp_c", "humidity")
FAULT_SEPARATOR = ";"
ADDED_COLUMNS = (("sensor_readings", "stimulus", "INTEGER"), ("sensor_readings", "probe_moisture", "REAL"), ("node_status", "cfg", "TEXT"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username   TEXT PRIMARY KEY,
    pw_hash    TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    msg_id     TEXT PRIMARY KEY,
    arch       TEXT NOT NULL,
    profile    TEXT NOT NULL,
    devices    INTEGER NOT NULL,
    t_sensor   REAL NOT NULL,
    t_decision REAL NOT NULL,
    t_actuator REAL NOT NULL,
    ts         REAL NOT NULL,
    broker     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_messages_arch_ts ON messages(arch, ts);
CREATE INDEX IF NOT EXISTS ix_messages_ts ON messages(ts);

""" + SENSOR_TABLE + """
CREATE INDEX IF NOT EXISTS ix_sensor_device_ts ON sensor_readings(device_id, ts);
CREATE INDEX IF NOT EXISTS ix_sensor_ts ON sensor_readings(ts);

CREATE TABLE IF NOT EXISTS actuator_events (
    msg_id      TEXT NOT NULL,
    device_id   TEXT NOT NULL,
    arch        TEXT NOT NULL,
    ts          REAL NOT NULL,
    action      TEXT NOT NULL,
    reason      TEXT NOT NULL,
    decision_ms REAL NOT NULL,
    broker      TEXT NOT NULL,
    UNIQUE (device_id, msg_id)
);
CREATE INDEX IF NOT EXISTS ix_actuator_device_ts ON actuator_events(device_id, ts);
CREATE INDEX IF NOT EXISTS ix_actuator_ts ON actuator_events(ts);

CREATE TABLE IF NOT EXISTS commands (
    msg_id    TEXT NOT NULL,
    device_id TEXT NOT NULL,
    ts        REAL NOT NULL,
    action    TEXT NOT NULL,
    broker    TEXT NOT NULL,
    UNIQUE (device_id, msg_id)
);
CREATE INDEX IF NOT EXISTS ix_commands_ts ON commands(ts);

CREATE TABLE IF NOT EXISTS anomalies (
    msg_id     TEXT NOT NULL,
    device_id  TEXT NOT NULL,
    arch       TEXT NOT NULL,
    ts         REAL NOT NULL,
    score      REAL NOT NULL,
    is_anomaly INTEGER NOT NULL,
    broker     TEXT NOT NULL,
    UNIQUE (device_id, msg_id)
);
CREATE INDEX IF NOT EXISTS ix_anomalies_device_ts ON anomalies(device_id, ts);
CREATE INDEX IF NOT EXISTS ix_anomalies_ts ON anomalies(ts);

CREATE TABLE IF NOT EXISTS power_readings (
    msg_id     TEXT NOT NULL,
    device_id  TEXT NOT NULL,
    arch       TEXT NOT NULL,
    tls        INTEGER NOT NULL,
    ts         REAL NOT NULL,
    current_ma REAL NOT NULL,
    voltage_v  REAL NOT NULL,
    power_mw   REAL NOT NULL,
    broker     TEXT NOT NULL,
    UNIQUE (device_id, msg_id)
);
CREATE INDEX IF NOT EXISTS ix_power_device_ts ON power_readings(device_id, ts);
CREATE INDEX IF NOT EXISTS ix_power_ts ON power_readings(ts);

CREATE TABLE IF NOT EXISTS node_status (
    node       TEXT NOT NULL,
    ts         REAL NOT NULL,
    wan_state  TEXT NOT NULL,
    queue_len  INTEGER NOT NULL,
    uptime_s   REAL,
    buffer_len INTEGER,
    wifi_rssi  REAL,
    event      TEXT,
    target     TEXT,
    cfg        TEXT,
    broker     TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_node_status ON node_status(node, ts, IFNULL(event, ''), IFNULL(target, ''));
CREATE INDEX IF NOT EXISTS ix_node_status_node_ts ON node_status(node, ts);
CREATE INDEX IF NOT EXISTS ix_node_status_ts ON node_status(ts);
CREATE INDEX IF NOT EXISTS ix_node_status_events ON node_status(ts) WHERE event IS NOT NULL;
CREATE TABLE IF NOT EXISTS panel_state (
    key   TEXT PRIMARY KEY,
    value REAL NOT NULL
);
"""

COLUMNS: dict[str, tuple[str, ...]] = {
    "results": ("msg_id", "arch", "profile", "devices", "t_sensor", "t_decision", "t_actuator", "ts"),
    "sensor": ("msg_id", "device_id", "arch", "ts", "soil_moisture", "temp_c", "humidity", "source",
               "soil_moisture_30", "soil_temp_c", "pressure_hpa", "lux", "rain", "sensor_faults", "stimulus", "probe_moisture"),
    "actuator": ("msg_id", "device_id", "arch", "ts", "action", "reason", "decision_ms"),
    "cmd": ("msg_id", "device_id", "ts", "action"),
    "anomaly": ("msg_id", "device_id", "arch", "ts", "score", "is_anomaly"),
    "power": ("msg_id", "device_id", "arch", "tls", "ts", "current_ma", "voltage_v", "power_mw"),
    "status": ("node", "ts", "wan_state", "queue_len", "uptime_s", "buffer_len", "wifi_rssi", "event", "target", "cfg"),
}
TABLES: dict[str, str] = {
    "results": "messages",
    "sensor": "sensor_readings",
    "actuator": "actuator_events",
    "cmd": "commands",
    "anomaly": "anomalies",
    "power": "power_readings",
    "status": "node_status",
}


def _insert_sql(kind: str) -> str:
    columns = (*COLUMNS[kind], "broker")
    names = ", ".join(columns)
    values = ", ".join(f":{c}" for c in columns)
    return f"INSERT OR IGNORE INTO {TABLES[kind]} ({names}) VALUES ({values})"


INSERTS: dict[str, str] = {kind: _insert_sql(kind) for kind in TABLES}


def _bindable(kind: str, row: dict[str, Any]) -> dict[str, Any]:
    if kind != "sensor":
        return row
    stimulus = row.get("stimulus")
    return {**row, "sensor_faults": FAULT_SEPARATOR.join(row.get("sensor_faults") or []) or None, "stimulus": None if stimulus is None else int(bool(stimulus))}


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()
        with self._write_lock:
            conn = self.conn()
            self._allow_absent_readings(conn)
            self._add_fault_column(conn)
            conn.executescript(SCHEMA)
            self._add_columns(conn)
            conn.commit()

    @staticmethod
    def _allow_absent_readings(conn: sqlite3.Connection) -> None:
        columns = conn.execute("PRAGMA table_info(sensor_readings)").fetchall()
        if not any(c["name"] in OPTIONAL_READING_COLUMNS and c["notnull"] for c in columns):
            return
        conn.executescript(
            "BEGIN IMMEDIATE;"
            "ALTER TABLE sensor_readings RENAME TO sensor_readings_required;"
            "DROP INDEX IF EXISTS ix_sensor_device_ts;"
            "DROP INDEX IF EXISTS ix_sensor_ts;"
            + SENSOR_TABLE +
            f"INSERT INTO sensor_readings ({SENSOR_TABLE_COLUMNS}) SELECT {SENSOR_TABLE_COLUMNS} FROM sensor_readings_required;"
            "DROP TABLE sensor_readings_required;"
            "COMMIT;"
        )

    @staticmethod
    def _add_columns(conn: sqlite3.Connection) -> None:
        for table, column, kind in ADDED_COLUMNS:
            present = {c["name"] for c in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in present:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    @staticmethod
    def _add_fault_column(conn: sqlite3.Connection) -> None:
        columns = conn.execute("PRAGMA table_info(sensor_readings)").fetchall()
        if columns and not any(c["name"] == "sensor_faults" for c in columns):
            conn.execute("ALTER TABLE sensor_readings ADD COLUMN sensor_faults TEXT")

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self.connect()
            self._local.conn = conn
        return conn

    def query(self, sql: str, params: Iterable[Any] | dict[str, Any] = ()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, params).fetchall()

    def execute(self, sql: str, params: Iterable[Any] | dict[str, Any] = ()) -> int:
        with self._write_lock:
            conn = self.conn()
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount

    def insert(self, kind: str, row: dict[str, Any], broker: str) -> bool:
        with self._write_lock:
            conn = self.conn()
            try:
                cur = conn.execute(INSERTS[kind], {**dict.fromkeys(COLUMNS[kind]), **_bindable(kind, row), "broker": broker})
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return cur.rowcount > 0

    def hub_seen(self) -> float | None:
        rows = self.query("SELECT value FROM panel_state WHERE key = 'hub_seen'")
        return float(rows[0]["value"]) if rows else None

    def mark_hub_seen(self, ts: float) -> None:
        self.execute("INSERT OR IGNORE INTO panel_state (key, value) VALUES ('hub_seen', ?)", (ts,))

    def get_user_hash(self, username: str) -> str | None:
        rows = self.query("SELECT pw_hash FROM users WHERE username = ?", (username,))
        return rows[0]["pw_hash"] if rows else None

    def set_user(self, username: str, pw_hash: str) -> bool:
        now = time.time()
        existed = self.get_user_hash(username) is not None
        self.execute(
            "INSERT INTO users (username, pw_hash, created_at, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(username) DO UPDATE SET pw_hash = excluded.pw_hash, updated_at = excluded.updated_at",
            (username, pw_hash, now, now),
        )
        return not existed

    def delete_user(self, username: str) -> bool:
        return self.execute("DELETE FROM users WHERE username = ?", (username,)) > 0

    def list_users(self) -> list[str]:
        return [r["username"] for r in self.query("SELECT username FROM users ORDER BY username")]

    def purge_older_than(self, cutoff_ts: float) -> dict[str, int]:
        removed: dict[str, int] = {}
        for table in TABLES.values():
            removed[table] = self.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff_ts,))
        return removed
