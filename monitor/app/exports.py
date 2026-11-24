from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from .db import Database

EXPORTS: dict[str, dict[str, Any]] = {
    "results": {
        "table": "messages",
        "columns": ["msg_id", "arch", "profile", "devices", "t_sensor", "t_decision", "t_actuator"],
        "arch": "column",
        "devices": False,
    },
    "sensors": {
        "table": "sensor_readings",
        "columns": ["msg_id", "device_id", "arch", "ts", "soil_moisture", "temp_c", "humidity", "source",
                    "soil_moisture_30", "soil_temp_c", "pressure_hpa", "lux", "rain"],
        "arch": "column",
        "devices": True,
    },
    "events": {
        "table": "actuator_events",
        "columns": ["msg_id", "device_id", "arch", "ts", "action", "reason", "decision_ms"],
        "arch": "column",
        "devices": True,
    },
    "commands": {
        "table": "commands",
        "columns": ["msg_id", "device_id", "ts", "action"],
        "arch": "via_sensor",
        "devices": True,
    },
    "anomalies": {
        "table": "anomalies",
        "columns": ["msg_id", "device_id", "arch", "ts", "score", "is_anomaly"],
        "arch": "column",
        "devices": True,
    },
    "power": {
        "table": "power_readings",
        "columns": ["msg_id", "device_id", "arch", "tls", "ts", "current_ma", "voltage_v", "power_mw"],
        "arch": "column",
        "devices": True,
    },
    "status": {
        "table": "node_status",
        "columns": ["node", "ts", "wan_state", "queue_len", "uptime_s", "buffer_len", "wifi_rssi", "event", "target"],
        "arch": None,
        "devices": False,
    },
}


CSV_HEADERS: dict[str, str] = {
    "msg_id": "msg_id",
    "arch": "arch",
    "profile": "profile",
    "devices": "devices",
    "t_sensor": "t_sensor",
    "t_decision": "t_decision",
    "t_actuator": "t_actuator",
    "device_id": "device_id",
    "ts": "ts",
    "soil_moisture": "soil_moisture_pct",
    "temp_c": "temp_c",
    "humidity": "humidity_pct",
    "source": "source",
    "action": "action",
    "reason": "reason",
    "decision_ms": "decision_ms",
    "current_ma": "current_ma",
    "voltage_v": "voltage_v",
    "power_mw": "power_mw",
    "ts_iso": "ts_utc",
    "t_sensor_iso": "t_sensor_utc",
    "t_decision_iso": "t_decision_utc",
    "t_actuator_iso": "t_actuator_utc",
    "tls": "tls",
    "score": "score",
    "is_anomaly": "is_anomaly",
    "node": "node",
    "wan_state": "wan_state",
    "queue_len": "queue_len",
    "uptime_s": "uptime_s",
    "buffer_len": "buffer_len",
    "wifi_rssi": "wifi_rssi_dbm",
    "event": "event",
    "target": "target",
    "soil_moisture_30": "soil_moisture_30_pct",
    "soil_temp_c": "soil_temp_c",
    "pressure_hpa": "pressure_hpa",
    "lux": "lux",
    "rain": "rain_pct",
    "family": "family",
    "round": "round",
    "outage_s": "outage_s",
    "store_forward": "store_forward",
    "status": "status",
    "clock_offset_ms": "clock_offset_ms",
    "profile_check": "profile_check",
    "store_forward_check": "store_forward_check",
    "duration_s": "duration_s",
    "run_id": "run_id",
}


def _safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _where(spec: dict[str, Any], arch: str | None, devices: Sequence[str]) -> tuple[str, list[Any]]:
    where, params = "", []
    if arch and spec["arch"] == "column":
        where += " AND arch = ?"
        params.append(arch)
    elif arch and spec["arch"] == "via_sensor":
        where += " AND device_id IN (SELECT DISTINCT device_id FROM sensor_readings WHERE arch = ?)"
        params.append(arch)
    if devices and spec["devices"]:
        where += f" AND device_id IN ({','.join('?' * len(devices))})"
        params.extend(devices)
    return where, params


def stream_csv(db: Database, kind: str, start: float, end: float, arch: str | None,
               devices: Sequence[str]) -> Iterable[str]:
    spec = EXPORTS[kind]
    where, params = _where(spec, arch, devices)
    cols = spec["columns"]
    time_cols = [c for c in cols if c == "ts" or c.startswith("t_")]
    header = [CSV_HEADERS.get(c, c) for c in cols]
    header += [CSV_HEADERS.get(c + "_iso", c + "_iso") for c in time_cols]

    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow(header)
    yield "﻿" + buf.getvalue()
    sql = f"SELECT {', '.join(cols)} FROM {spec['table']} WHERE ts >= ? AND ts <= ?{where} ORDER BY ts"
    conn = db.connect()
    try:
        cursor = conn.execute(sql, [start, end, *params])
        while True:
            rows = cursor.fetchmany(1000)
            if not rows:
                break
            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            for r in rows:
                writer.writerow([_safe_cell(r[c]) for c in cols] + [_iso(r[c]) for c in time_cols])
            yield buf.getvalue()
    finally:
        conn.close()
