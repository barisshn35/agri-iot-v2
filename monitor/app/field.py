from __future__ import annotations

from collections import defaultdict
from typing import Any, Sequence

from .analytics import Window, intervals_from_transitions, integrate_energy, mark_gaps
from .db import TABLES, Database

SENSOR_METRICS: dict[str, str] = {
    "soil": "soil_moisture",
    "soil30": "soil_moisture_30",
    "temp": "temp_c",
    "soil_temp": "soil_temp_c",
    "humidity": "humidity",
    "pressure": "pressure_hpa",
    "lux": "lux",
    "rain": "rain",
}
POWER_METRICS: dict[str, str] = {"power": "power_mw", "current": "current_ma", "voltage": "voltage_v"}
MAX_SERIES = 8
MAX_EVENTS = 500
MAX_MARKERS = 500
MAX_LIVE_DEVICES = 50
MAX_KNOWN_DEVICES = 2000
MAX_NODES = 50
MAX_FAULT_EVENTS = 50
FIELD_DEVICES = ("n1", "n2")
FIELD_POWER_DEVICE = "n1"

SENSOR_FIELDS = ("device_id", "arch", "ts", "soil_moisture", "temp_c", "humidity", "source",
                 "soil_moisture_30", "soil_temp_c", "pressure_hpa", "lux", "rain", "sensor_faults", "stimulus", "probe_moisture")
_ID_COLUMNS = {("sensor_readings", "device_id"), ("power_readings", "device_id"), ("node_status", "node")}


def _filters(arch: str | None, devices: Sequence[str], id_col: str = "device_id") -> tuple[str, list[Any]]:
    sql, params = [], []
    if arch:
        sql.append("arch = ?")
        params.append(arch)
    if devices:
        sql.append(f"{id_col} IN ({','.join('?' * len(devices))})")
        params.extend(devices)
    return "".join(" AND " + s for s in sql), params


def _distinct_ids(db: Database, table: str, col: str, limit: int) -> list[str]:
    assert (table, col) in _ID_COLUMNS
    rows = db.query(
        f"WITH RECURSIVE d(id) AS (SELECT MIN({col}) FROM {table} UNION ALL "
        f"SELECT (SELECT MIN({col}) FROM {table} WHERE {col} > d.id) FROM d WHERE d.id IS NOT NULL) "
        "SELECT id FROM d WHERE id IS NOT NULL LIMIT ?", (limit,))
    return [r["id"] for r in rows]


def _latest_sensor(db: Database, device_id: str):
    rows = db.query(f"SELECT {', '.join(SENSOR_FIELDS)} FROM sensor_readings "
                    "WHERE device_id = ? ORDER BY ts DESC LIMIT 1", (device_id,))
    return rows[0] if rows else None


def device_status(db: Database, now: float, stale_after: int, arch: str | None,
                  devices: Sequence[str]) -> dict[str, Any]:
    out = []
    total = 0
    for dev in _distinct_ids(db, "sensor_readings", "device_id", MAX_KNOWN_DEVICES):
        if devices and dev not in devices:
            continue
        r = _latest_sensor(db, dev)
        if r is None or (arch and r["arch"] != arch):
            continue
        total += 1
        if len(out) >= MAX_LIVE_DEVICES:
            continue
        recent = db.query("SELECT ts FROM sensor_readings WHERE device_id = ? ORDER BY ts DESC LIMIT 20", (dev,))
        ts_list = sorted(x["ts"] for x in recent)
        diffs = sorted(b - a for a, b in zip(ts_list, ts_list[1:]) if b > a)
        interval = diffs[len(diffs) // 2] if diffs else None
        valve = db.query("SELECT action FROM actuator_events WHERE device_id = ? ORDER BY ts DESC LIMIT 1", (dev,))
        age = now - r["ts"]
        out.append({
            **dict(r),
            "age_s": round(age, 1),
            "stale": age > stale_after,
            "interval_s": round(interval, 1) if interval else None,
            "valve": valve[0]["action"] if valve else None,
        })
    return {"devices": out, "total": total, "limit": MAX_LIVE_DEVICES}


def _latest_events(db: Database) -> dict[str, str]:
    rows = db.query("SELECT target, event FROM node_status WHERE event IS NOT NULL AND target IS NOT NULL ORDER BY ts")
    return {r["target"]: r["event"] for r in rows}


def node_status(db: Database, now: float, stale_after: int) -> list[dict[str, Any]]:
    latest_events = _latest_events(db)
    out = []
    for node in _distinct_ids(db, "node_status", "node", MAX_NODES):
        r = db.query("SELECT node, ts, wan_state, queue_len, uptime_s, buffer_len, wifi_rssi, cfg FROM node_status "
                     "WHERE node = ? ORDER BY event IS NOT NULL, ts DESC LIMIT 1", (node,))[0]
        out.append({**dict(r), "stale": now - r["ts"] > stale_after,
                    "lost": latest_events.get(node) == "node_lost"})
    return out


def known_devices(db: Database) -> list[dict[str, str]]:
    seen: dict[str, str] = {}
    for dev in _distinct_ids(db, "sensor_readings", "device_id", MAX_KNOWN_DEVICES):
        r = _latest_sensor(db, dev)
        seen[dev] = r["arch"] if r else ""
    for dev in _distinct_ids(db, "power_readings", "device_id", MAX_KNOWN_DEVICES):
        seen.setdefault(dev, "")
    return [{"device_id": d, "arch": a} for d, a in sorted(seen.items())]


def _bucketed(db: Database, table: str, col: str, window: Window, where: str, params: list[Any],
              id_col: str = "device_id", agg: str = "AVG") -> dict[str, list[tuple[float, float]]]:
    assert agg in ("AVG", "MAX")
    rows = db.query(
        f"SELECT {id_col} AS id, CAST((ts - ?) / ? AS INTEGER) AS b, {agg}({col}) AS v "
        f"FROM {table} WHERE ts >= ? AND ts < ? AND {col} IS NOT NULL{where} "
        f"GROUP BY {id_col}, b ORDER BY {id_col}, b",
        [window.start, window.step, window.start, window.end + window.step, *params],
    )
    out: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for r in rows:
        out[r["id"]].append((window.start + r["b"] * window.step, round(r["v"], 3)))
    return out


def _limit_ids(ids: Sequence[str]) -> tuple[list[str], bool]:
    ids = sorted(ids)
    return ids[:MAX_SERIES], len(ids) > MAX_SERIES


def valve_intervals(db: Database, window: Window, arch: str | None, devices: Sequence[str]) -> list[dict]:
    where, params = _filters(arch, devices)
    rows = db.query(
        "SELECT device_id, arch, ts, action FROM actuator_events WHERE ts >= ? AND ts <= ?" + where +
        " ORDER BY device_id, ts", [window.start, window.end + window.step, *params])
    by_dev: dict[str, list[tuple[float, str]]] = defaultdict(list)
    arch_of: dict[str, str] = {}
    for r in rows:
        by_dev[r["device_id"]].append((r["ts"], r["action"]))
        arch_of[r["device_id"]] = r["arch"]
    prior = db.query(
        "SELECT a.device_id, a.arch, a.action FROM actuator_events a JOIN (SELECT device_id AS d, MAX(ts) AS mts "
        "FROM actuator_events WHERE ts < ?" + where + " GROUP BY device_id) m ON a.device_id = m.d AND a.ts = m.mts",
        [window.start, *params])
    for r in prior:
        if r["action"] == "open":
            by_dev[r["device_id"]].insert(0, (float(window.start), "open"))
            arch_of.setdefault(r["device_id"], r["arch"])
    out = []
    for dev, events in sorted(by_dev.items()):
        for s, e in intervals_from_transitions(events, "open", "close", window.end):
            out.append({"device_id": dev, "arch": arch_of.get(dev), "start": s, "end": e})
    return out


def wan_intervals(db: Database, window: Window) -> list[dict]:
    rows = db.query(
        "SELECT node, ts, wan_state FROM (SELECT node, ts, wan_state, "
        "LAG(wan_state) OVER (PARTITION BY node ORDER BY ts) AS prev FROM node_status "
        "WHERE ts >= ? AND ts <= ?) WHERE prev IS NULL OR prev != wan_state ORDER BY node, ts",
        (window.start, window.end + window.step))
    by_node: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for r in rows:
        by_node[r["node"]].append((r["ts"], r["wan_state"]))
    for node in _distinct_ids(db, "node_status", "node", MAX_NODES):
        prior = db.query("SELECT wan_state FROM node_status WHERE node = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                         (node, window.start))
        if prior and prior[0]["wan_state"] == "down":
            by_node[node].insert(0, (float(window.start), "down"))
    out = []
    for node, events in sorted(by_node.items()):
        for s, e in intervals_from_transitions(events, "down", "up", window.end):
            out.append({"node": node, "start": s, "end": e})
    return out


FIRST_TABLES = ("sensor_readings", "power_readings", "actuator_events", "node_status")
ENERGY_LIMIT_S = 30 * 86400


def first_record(db: Database, table: str) -> float | None:
    if table not in FIRST_TABLES:
        raise ValueError(table)
    row = db.query(f"SELECT MIN(ts) AS t FROM {table}")
    return row[0]["t"] if row and row[0]["t"] is not None else None


def sensor_series(db: Database, metric: str, window: Window, arch: str | None,
                  devices: Sequence[str], agg: str = "avg") -> dict[str, Any]:
    col = SENSOR_METRICS[metric]
    where, params = _filters(arch, devices)
    buckets = _bucketed(db, "sensor_readings", col, window, where, params, agg=agg.upper())
    ids, truncated = _limit_ids(list(buckets))
    series = [{"name": d, "points": mark_gaps(buckets[d], window.step, floor_s=15)} for d in ids]
    arch_rows = db.query(
        "SELECT device_id, arch FROM sensor_readings WHERE ts >= ? AND ts < ?" + where +
        " GROUP BY device_id", [window.start, window.end + window.step, *params])
    arch_of = {r["device_id"]: r["arch"] for r in arch_rows}
    for s in series:
        s["arch"] = arch_of.get(s["name"])

    anomalies = []
    lookup = {d: dict(buckets[d]) for d in ids}
    rows = db.query(
        "SELECT device_id, arch, ts, score FROM anomalies WHERE is_anomaly = 1 AND ts >= ? AND ts < ?" + where +
        " ORDER BY ts DESC LIMIT ?", [window.start, window.end + window.step, *params, MAX_MARKERS])
    for r in rows:
        if r["device_id"] not in lookup:
            continue
        b = window.start + int((r["ts"] - window.start) // window.step) * window.step
        v = lookup[r["device_id"]].get(b)
        if v is None:
            near = db.query(f"SELECT {col} AS v FROM sensor_readings WHERE device_id = ? AND {col} IS NOT NULL "
                            "ORDER BY ABS(ts - ?) LIMIT 1", (r["device_id"], r["ts"]))
            v = near[0]["v"] if near else None
        anomalies.append({"device_id": r["device_id"], "arch": r["arch"], "ts": r["ts"],
                          "bucket": b, "value": v, "score": round(r["score"], 4)})

    return {
        "series": series,
        "truncated": truncated,
        "anomalies": anomalies,
        "valves": [v for v in valve_intervals(db, window, arch, devices) if v["device_id"] in lookup],
        "wan": wan_intervals(db, window),
    }


def irrigation_events(db: Database, window: Window, arch: str | None, devices: Sequence[str]) -> dict[str, Any]:
    where, params = _filters(arch, devices)
    span = [window.start, window.end + window.step]
    rows = db.query(
        "SELECT device_id, arch, ts, action, reason, decision_ms FROM actuator_events "
        "WHERE ts >= ? AND ts < ?" + where + " ORDER BY ts DESC LIMIT ?", [*span, *params, MAX_EVENTS])
    device_where = ""
    device_params: list[Any] = []
    if arch:
        device_where += " AND c.device_id IN (SELECT DISTINCT device_id FROM sensor_readings WHERE arch = ?)"
        device_params.append(arch)
    if devices:
        device_where += f" AND c.device_id IN ({','.join('?' * len(devices))})"
        device_params.extend(devices)
    counts = db.query(
        "SELECT COUNT(*) AS commands, COUNT(a.msg_id) AS confirmed FROM commands c "
        "LEFT JOIN actuator_events a ON a.device_id = c.device_id AND a.msg_id = c.msg_id "
        "WHERE c.ts >= ? AND c.ts < ?" + device_where, [*span, *device_params])[0]
    return {"events": [dict(r) for r in rows], "commands": counts["commands"], "confirmed": counts["confirmed"]}


def power_series(db: Database, metric: str, window: Window, arch: str | None, devices: Sequence[str],
                 max_gap_s: float, agg: str = "avg") -> dict[str, Any]:
    col = POWER_METRICS[metric]
    where, params = _filters(arch, devices)
    buckets = _bucketed(db, "power_readings", col, window, where, params, agg=agg.upper())
    ids, truncated = _limit_ids(list(buckets))
    series = [{"name": d, "points": mark_gaps(buckets[d], window.step, floor_s=15)} for d in ids]

    segments: list[dict] = []
    energy: list[dict] = []
    span = [window.start, window.end + window.step]
    current: dict[str, Any] | None = None
    samples: list[tuple[float, float, tuple[str, int]]] = []

    def flush(device: str) -> None:
        totals = integrate_energy(samples, max_gap_s, window.start, window.end + window.step)
        for (group_arch, tls), acc in sorted(totals.items()):
            energy.append({"device_id": device, "arch": group_arch, "tls": bool(tls),
                           "energy_mwh": round(acc["energy_mwh"], 4), "seconds": round(acc["seconds"], 1),
                           "avg_mw": round(acc["avg_mw"], 3)})

    if window.range_s > ENERGY_LIMIT_S:
        return {"series": series, "truncated": truncated, "tls": [], "energy": None, "energy_limited": True,
                "wan": wan_intervals(db, window)}
    device = None
    cursor = db.conn().execute(
        "SELECT device_id, ts, power_mw, arch, tls FROM power_readings WHERE ts >= ? AND ts < ?" + where +
        " ORDER BY device_id, ts", [*span, *params])
    for r in cursor:
        if r["device_id"] != device:
            if device is not None:
                flush(device)
            device, samples, current = r["device_id"], [], None
        samples.append((r["ts"], r["power_mw"], (r["arch"], r["tls"])))
        if device not in ids:
            continue
        if current and current["tls"] == bool(r["tls"]):
            current["end"] = r["ts"]
        else:
            current = {"device_id": device, "tls": bool(r["tls"]), "start": r["ts"], "end": r["ts"]}
            segments.append(current)
    if device is not None:
        flush(device)
    return {"series": series, "truncated": truncated, "tls": segments, "energy": energy, "energy_limited": False,
            "wan": wan_intervals(db, window)}


def node_events(db: Database, window: Window) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT node, ts, event, target FROM node_status WHERE event IS NOT NULL AND ts >= ? AND ts < ? "
        "ORDER BY ts DESC LIMIT ?", (window.start, window.end + window.step, MAX_EVENTS))
    return [dict(r) for r in rows]


def field_nodes(db: Database, now: float, stale_after: int) -> dict[str, Any]:
    nodes = {n["node"]: n for n in node_status(db, now, stale_after)}
    devices = {}
    for device in FIELD_DEVICES:
        reading = _latest_sensor(db, device)
        valve = db.query("SELECT action, ts, decision_ms, msg_id FROM actuator_events WHERE device_id = ? "
                         "ORDER BY ts DESC LIMIT 1", (device,))
        latest_power = db.query("SELECT ts, current_ma, voltage_v, power_mw, tls FROM power_readings "
                                "WHERE device_id = ? ORDER BY ts DESC LIMIT 1", (device,))
        heartbeat = nodes.get(device)
        seen = [t for t in (reading["ts"] if reading else None, heartbeat["ts"] if heartbeat else None) if t is not None]
        valve_row = None
        if valve:
            row = dict(valve[0])
            msg_id = row.pop("msg_id") or ""
            row["flow"] = None if row["action"] != "open" else not msg_id.endswith(".no_flow")
            valve_row = row
        devices[device] = {
            "heartbeat": heartbeat,
            "reading": {**dict(reading), "stimulus": None if reading["stimulus"] is None else bool(reading["stimulus"])} if reading else None,
            "age_s": round(now - reading["ts"], 1) if reading else None,
            "stale": now - reading["ts"] > stale_after if reading else None,
            "valve": valve_row,
            "power": {**dict(latest_power[0]), "tls": bool(latest_power[0]["tls"])} if latest_power else None,
            "last_seen": max(seen) if seen else None,
        }
    power = db.query("SELECT arch, tls, ts FROM power_readings WHERE device_id = ? ORDER BY ts DESC LIMIT 1",
                     (FIELD_POWER_DEVICE,))
    hub_status = nodes.get("hub") or nodes.get("fieldfog")
    faults = db.query("SELECT ts, wan_state, queue_len FROM node_status WHERE node = 'fieldfog' "
                      "ORDER BY ts DESC LIMIT ?", (MAX_FAULT_EVENTS,))
    return {
        "devices": devices,
        "hub": {
            "mode": power[0]["arch"] if power else None,
            "tls": bool(power[0]["tls"]) if power else None,
            "wan_state": hub_status["wan_state"] if hub_status else None,
            "status_ts": hub_status["ts"] if hub_status else None,
            "stale": hub_status["stale"] if hub_status else None,
            "faults": [dict(r) for r in faults],
        },
        "stale_after": stale_after,
    }


def table_counts(db: Database) -> dict[str, int]:
    return {t: db.query(f"SELECT COUNT(*) AS c FROM {t}")[0]["c"] for t in TABLES.values()}
