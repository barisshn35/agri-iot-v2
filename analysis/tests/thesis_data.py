from __future__ import annotations

import csv
import json
import random
from pathlib import Path

ARCHES = ["edge", "fog", "cloud"]
PROFILES = ["good", "rural", "poor"]
LOADS = [(100, 5.0), (50, 1.0), (500, 5.0)]
OUTAGES = [30, 120, 600]
VMS = ["cloud", "fog", "edge1", "edge2"]
BASE_MS = {"edge": 20.0, "fog": 30.0, "cloud": 80.0}
PROFILE_MS = {"good": 0.0, "rural": 40.0, "poor": 150.0}
PRE_MODEL_DROP_MS = 10.0
ONSET_S = 10
LATENCY_WINDOW_S = 60
UNSTABLE = ("cloud", "poor", 500, 5.0)


def write_rows(path: Path, fields: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def latency_value(rng: random.Random, arch: str, profile: str, pre_model: bool) -> float:
    value = BASE_MS[arch] + PROFILE_MS[profile] + rng.uniform(-3.0, 3.0)
    return round(value - PRE_MODEL_DROP_MS if pre_model else value, 3)


def service_rows(published: float, processed: float, scored: float, dropped: float) -> list[dict]:
    totals = [
        ("vs_messages_published_total", "", published),
        ("decision_messages_total", "kind=sensor,result=ok", processed),
        ("decision_outputs_total", "kind=anomaly,outcome=sent", scored),
        ("decision_anomaly_dropped_total", "", dropped),
        ("decision_messages_total", "kind=anomaly,result=no_model", 3.0),
        ("decision_inference_seconds_count", "", scored),
        ("decision_inference_seconds_sum", "", scored * 0.004),
    ]
    rows = []
    for metric, labels, value in totals:
        rows.append({"vm": "fog", "metric": metric, "labels": labels, "phase": "start", "value": 0.0})
        rows.append({"vm": "fog", "metric": metric, "labels": labels, "phase": "end", "value": value})
    return rows


def resource_rows(start: float, end: float, arch: str) -> list[dict]:
    rows = []
    ts = start
    while ts <= end:
        rows.append({"ts": ts, "series": "container_cpu_cores", "vm": "fog", "service": "decision", "value": 0.2})
        rows.append({"ts": ts, "series": "container_memory_bytes", "vm": "fog", "service": "decision", "value": 9.0e7})
        for vm in VMS:
            busy = 40.0 if (arch == "cloud" and vm == "cloud") or (arch != "cloud" and vm != "cloud") else 5.0
            rows.append({"ts": ts, "series": "vm_cpu_pct", "vm": vm, "service": "", "value": busy})
        ts += 15
    return rows


def router_rows(arch: str, published: float, sync: bool) -> list[dict]:
    per_reading = 400 if arch == "cloud" else (60 if sync else 2)
    total = int(published * per_reading)
    return [
        {"iface": "wan-a", "phase": "start", "tx_bytes": 1000, "rx_bytes": 500},
        {"iface": "wan-a", "phase": "end", "tx_bytes": 1000 + total, "rx_bytes": 500 + total // 10},
    ]


def meta(run_id: str, condition: dict, start: float, seconds: float, outage: dict | None) -> dict:
    return {
        "run_id": run_id,
        "status": "ok",
        "attempt": 1,
        "condition": condition,
        "window": {"start": start, "end": start + seconds, "seconds": seconds},
        "outage": outage,
        "counters": {"decision_ack_timeouts_total": 0, "sf_lost_messages_total": 0, "sf_dropped_messages_total": 0},
        "clock_window": {"status": "ok", "vms": {vm: {"on_path": vm != "cloud", "max_abs_offset_ms": 0.2 + 0.1 * k} for k, vm in enumerate(VMS)}},
    }


def sync_event_rows(results: list[dict], anomalies: list[dict], delivered) -> list[dict]:
    rows = []
    for r in results:
        rx = delivered(r["t_actuator"])
        if rx is not None:
            rows.append({"kind": "event", "event": "result", "msg_id": "result." + r["msg_id"], "ts": r["t_actuator"], "rx_ts": rx,
                         "payload_bytes": 120, "window_start": "", "window_end": ""})
    for a in anomalies:
        if a["is_anomaly"] == "True":
            rx = delivered(a["ts"])
            if rx is not None:
                rows.append({"kind": "event", "event": "anomaly", "msg_id": "anomaly." + a["msg_id"], "ts": a["ts"], "rx_ts": rx,
                             "payload_bytes": 200, "window_start": "", "window_end": ""})
    return rows


def sync_summary_rows(devices: int, first: float, last: float, delivered) -> list[dict]:
    rows = []
    w0 = (first // 60) * 60
    while w0 < last:
        rx = delivered(w0 + 60)
        if rx is not None:
            for d in range(min(devices, 4)):
                rows.append({"kind": "summary", "event": "", "msg_id": f"summary.dev{d}.{int(w0)}", "ts": "", "rx_ts": rx,
                             "payload_bytes": 300, "window_start": w0, "window_end": w0 + 60})
        w0 += 60
    return rows


SYNC_FIELDS = ["kind", "event", "msg_id", "ts", "rx_ts", "payload_bytes", "window_start", "window_end"]


def latency_run(root: Path, run_id: str, start: float, arch: str, profile: str, devices: int, interval: float, rep: int, sync: bool, rng: random.Random) -> None:
    d = root / run_id
    d.mkdir(parents=True)
    seconds = LATENCY_WINDOW_S
    end = start + seconds
    onset = start + ONSET_S
    offered = devices / interval
    unstable = (arch, profile, devices, interval) == UNSTABLE
    published = offered * seconds
    processed = published * (0.5 if unstable else 1.0)
    results, anomalies, labels = [], [], []
    for k in range(-5, seconds + 6):
        t = start + k
        lat = latency_value(rng, arch, profile, t < onset)
        msg_id = f"dev{k % 2}.{k + 100}"
        results.append({"msg_id": msg_id, "t_sensor": t, "t_decision": round(t + lat * 0.0006, 6), "t_actuator": round(t + lat / 1000, 6),
                        "latency_ms": lat, "decision_ms": 2.0})
        if t >= onset:
            device, seq = f"dev{k % 2}", k + 100
            flagged = k % 7 == 0
            anomalies.append({"msg_id": f"{device}.{seq}", "device_id": device, "ts": t, "is_anomaly": "True" if flagged else "False"})
            if k % 7 == 0 or k % 11 == 0:
                labels.append({"device_id": device, "seq": seq, "ts": t})
    condition = {"experiment": "latency", "arch": arch, "profile": profile, "devices": devices, "interval_s": interval,
                 "outage_s": 0, "store_forward": False, "rep": rep}
    (d / "meta.json").write_text(json.dumps(meta(run_id, condition, start, seconds, None)), encoding="utf-8")
    write_rows(d / "results.csv", ["msg_id", "t_sensor", "t_decision", "t_actuator", "latency_ms", "decision_ms"], results)
    write_rows(d / "anomaly.csv", ["msg_id", "device_id", "ts", "is_anomaly"], anomalies)
    write_rows(d / "labels.csv", ["device_id", "seq", "ts"], labels)
    write_rows(d / "service_metrics.csv", ["vm", "metric", "labels", "phase", "value"], service_rows(published, processed, len(anomalies) * 3.0, 2.0))
    write_rows(d / "resources.csv", ["ts", "series", "vm", "service", "value"], resource_rows(start, end, arch))
    write_rows(d / "router_counters.csv", ["iface", "phase", "tx_bytes", "rx_bytes"], router_rows(arch, published, sync))
    if sync:
        rows = sync_event_rows(results, anomalies, lambda ts: round(ts + 0.05, 6))
        rows += sync_summary_rows(devices, start, end, lambda ts: ts + 0.3)
        write_rows(d / "sync.csv", SYNC_FIELDS, rows)


def outage_run(root: Path, run_id: str, start: float, arch: str, outage_s: int, store_forward: bool, sync: bool, rng: random.Random) -> None:
    d = root / run_id
    d.mkdir(parents=True)
    devices, interval = 2, 5.0
    seconds = outage_s + 90
    end = start + seconds
    down, up = start + 30, start + 30 + outage_s
    published = devices / interval * seconds
    results, anomalies, readings = [], [], []
    for k in range(0, seconds, 5):
        t = start + k
        if arch == "cloud" and down <= t < up:
            if store_forward:
                act = up + 2.0 + k * 0.001
                results.append({"msg_id": f"dev0.{k}", "t_sensor": t, "t_decision": act - 0.01, "t_actuator": act,
                                "latency_ms": round((act - t) * 1000, 3), "decision_ms": 2.0})
            continue
        lat = latency_value(rng, arch, "rural", False)
        results.append({"msg_id": f"dev0.{k}", "t_sensor": t, "t_decision": round(t + lat * 0.0006, 6), "t_actuator": round(t + lat / 1000, 6),
                        "latency_ms": lat, "decision_ms": 2.0})
        anomalies.append({"msg_id": f"dev0.{k}", "device_id": "dev0", "ts": t, "is_anomaly": "True" if k % 15 == 0 else "False"})
    for dev in range(devices):
        for k in range(0, seconds, int(interval)):
            t = start + k + dev * 0.5
            if down <= t < up and arch == "cloud" and not store_forward and k % 10:
                continue
            rx = up + 1.0 if (down <= t < up and arch == "cloud") else t + 0.2
            readings.append({"device_id": f"dev{dev}", "ts": t, "rx_ts": rx, "broker": "cloud" if arch == "cloud" else "fog"})
    condition = {"experiment": "outage", "arch": arch, "profile": "rural", "devices": devices, "interval_s": interval,
                 "outage_s": outage_s, "store_forward": store_forward, "rep": 1}
    (d / "meta.json").write_text(json.dumps(meta(run_id, condition, start, seconds, {"down_ts": down, "up_ts": up})), encoding="utf-8")
    write_rows(d / "results.csv", ["msg_id", "t_sensor", "t_decision", "t_actuator", "latency_ms", "decision_ms"], results)
    write_rows(d / "anomaly.csv", ["msg_id", "device_id", "ts", "is_anomaly"], anomalies)
    write_rows(d / "readings.csv", ["device_id", "ts", "rx_ts", "broker"], readings)
    write_rows(d / "service_metrics.csv", ["vm", "metric", "labels", "phase", "value"], service_rows(published, published, len(anomalies), 0.0))
    write_rows(d / "resources.csv", ["ts", "series", "vm", "service", "value"], resource_rows(start, end, arch))
    write_rows(d / "router_counters.csv", ["iface", "phase", "tx_bytes", "rx_bytes"], router_rows(arch, published, sync))
    if sync:
        def delivered(ts):
            if down <= ts < up:
                return round(up + 1.5, 6) if store_forward else None
            return round(ts + 0.05, 6)
        rows = sync_event_rows(results, anomalies, delivered)
        rows += sync_summary_rows(devices, start, end, delivered)
        write_rows(d / "sync.csv", SYNC_FIELDS, rows)


def build_campaign(root: Path, arches: list[str], with_outage: bool, sync: bool, seed: int) -> Path:
    rng = random.Random(seed)
    root.mkdir(parents=True, exist_ok=True)
    start = 1_790_000_000.0
    for arch in arches:
        for profile in PROFILES:
            for devices, interval in LOADS:
                for rep in (1, 2):
                    run_id = f"latency-{arch}-{profile}-n{devices}-i{int(interval)}-r{rep}"
                    latency_run(root, run_id, start, arch, profile, devices, interval, rep, sync, rng)
                    start += 1000
        if with_outage:
            for outage_s in OUTAGES:
                for store_forward in (False, True):
                    run_id = f"outage-{arch}-o{outage_s}-sf{int(store_forward)}"
                    outage_run(root, run_id, start, arch, outage_s, store_forward, sync, rng)
                    start += 1000
    return root
