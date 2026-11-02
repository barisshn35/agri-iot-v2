from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from .db import Database

EXPORTS: dict[str, dict[str, Any]] = {
    "messages": {
        "table": "messages",
        "columns": ["msg_id", "arch", "profile", "devices", "t_sensor", "t_decision", "t_actuator", "latency_ms"],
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


def load_csv_headers(locales_dir: Path) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for path in sorted(locales_dir.glob("*.json")):
        lang = path.stem
        if not lang.isalpha() or len(lang) > 8:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        csv_keys = data.get("csv", {})
        if isinstance(csv_keys, dict):
            out[lang] = {k: v for k, v in csv_keys.items() if isinstance(v, str)}
    return out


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


def stream_csv(db: Database, kind: str, start: float, end: float, arch: str | None, devices: Sequence[str],
               headers: dict[str, str] | None) -> Iterable[str]:
    spec = EXPORTS[kind]
    where, params = _where(spec, arch, devices)
    cols = spec["columns"]
    time_cols = [c for c in cols if c == "ts" or c.startswith("t_")]
    header = [(headers or {}).get(c, c) for c in cols]
    header += [(headers or {}).get(c + "_iso", c + "_iso") for c in time_cols]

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
