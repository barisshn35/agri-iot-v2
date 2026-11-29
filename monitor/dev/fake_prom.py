#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VMS = ["access", "edge1", "edge2", "fog", "router", "cloud", "monitoring"]
BASE = {"access": 6, "edge1": 22, "edge2": 20, "fog": 35, "router": 8, "cloud": 48, "monitoring": 15}
ALWAYS_DOWN = {"edge2"}
FIRST_DAYS = {"raw": 15.0, "summary": 20.0}
LT_SERIES = re.compile(r"agri_lt:vm_([a-z_]+):(avg|max)5m")


def is_up(vm: str, t: float) -> bool:
    return vm not in ALWAYS_DOWN and not (vm == "router" and (t % 1200) < 180)


def value(kind: str, vm: str, t: float) -> float:
    b = BASE[vm]
    phase = sum(map(ord, vm)) % 100
    if kind == "steal":
        return max(0.0, 1.5 + math.sin(t / 200 + phase))
    if kind == "offset_ms":
        return 0.3 * math.sin(t / 400 + phase)
    if kind == "freq_ppm":
        return 4.0 + 1.5 * math.sin(t / 900 + phase)
    if kind == "disk":
        return 40 + b
    if kind == "cpu":
        return max(0.5, min(99, b + 12 * math.sin(t / 300 + phase) + 6 * math.sin(t / 37 + phase)))
    if kind == "ram":
        return max(5, min(97, 30 + b / 2 + 5 * math.sin(t / 900 + phase)))
    if kind == "net_tx":
        return max(0.0, (b * 4000) * (1.2 + math.sin(t / 120 + phase)))
    if kind == "net_rx":
        return max(0.0, (b * 6000) * (1.2 + math.cos(t / 150 + phase)))
    return 1.0 if is_up(vm, t) else 0.0


JOBS = {"node": 7, "cadvisor": 4, "mosquitto-exporter": 2, "decision": 2, "gateway": 2, "vsensors": 2, "nodewatch": 1}


def job_result(query: str, t: float) -> list[dict]:
    down = 0 if (t % 600) > 60 else 1
    result = []
    for job, total in JOBS.items():
        value = total if query.startswith("count") else total - down if job == "decision" else total - len(ALWAYS_DOWN) if job == "node" else total
        result.append({"metric": {"job": job}, "value": [t, str(value)]})
    return result


ROLES = {"access": "access", "edge1": "edge", "edge2": "edge", "fog": "fog", "router": "router", "cloud": "cloud", "monitoring": "monitoring"}
CONTAINERS = [("fog", "decision", 0.21, 180), ("fog", "gateway", 0.05, 60), ("fog", "mosquitto", 0.12, 40),
              ("cloud", "decision", 0.08, 170), ("cloud", "mosquitto", 0.1, 45), ("edge1", "vsensors", 0.09, 70)]
ALERTS = [{"labels": {"alertname": "DiskAbove85", "severity": "warning", "vm": "fog", "mountpoint": "/"}, "state": "firing", "activeAt": "2026-11-03T00:00:00Z"},
          {"labels": {"alertname": "ClockOffsetHighDuringMeasure", "severity": "critical", "vm": "edge1"}, "state": "firing", "activeAt": "2026-11-03T00:00:00Z"}]


def extra_result(query: str, t: float) -> list[dict] | None:
    if query.startswith("min_over_time(timestamp("):
        days = FIRST_DAYS["summary" if "agri_lt:" in query else "raw"]
        return [{"metric": {}, "value": [t, str(t - days * 86400)]}]
    if "agri_lt:alerts_firing" in query:
        return []
    if query.startswith('up{job=~"node|nodewatch"}'):
        rows = [{"metric": {"vm": vm, "role": ROLES[vm], "job": "node"}, "value": [t, "1" if is_up(vm, t) else "0"]} for vm in VMS]
        rows.append({"metric": {"vm": "hub", "role": "hub", "job": "nodewatch"}, "value": [t, "1"]})
        return rows
    if "container_cpu" in query:
        return [{"metric": {"vm": vm, "name": name}, "value": [t, str(cpu)]} for vm, name, cpu, _ in CONTAINERS]
    if "container_memory" in query:
        return [{"metric": {"vm": vm, "name": name}, "value": [t, str(mb * 1048576)]} for vm, name, _, mb in CONTAINERS]
    if "broker_" in query:
        scale = 3 if "clients" in query else (40000 if "bytes" in query else 300)
        return [{"metric": {"vm": vm}, "value": [t, str(scale)]} for vm in ("fog", "cloud")]
    return None


def classify(query: str) -> str:
    found = LT_SERIES.search(query)
    if found:
        return found.group(1)
    if "by (job)" in query:
        return "jobs"
    if "steal" in query:
        return "steal"
    if "node_timex_frequency" in query:
        return "freq_ppm"
    if "node_timex" in query:
        return "offset_ms"
    if "node_filesystem" in query:
        return "disk"
    if query.startswith("up{"):
        return "up"
    if "node_cpu_seconds_total" in query:
        return "cpu"
    if "MemAvailable" in query:
        return "ram"
    if "transmit" in query:
        return "net_tx"
    if "receive" in query:
        return "net_rx"
    return "unknown"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, body: dict, status: int = 200) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/api/v1/alerts":
            return self._send({"status": "success", "data": {"alerts": ALERTS}})
        extra = extra_result(q.get("query", ""), float(q.get("time", time.time())))
        if extra is not None:
            return self._send({"status": "success", "data": {"resultType": "vector", "result": extra}})
        kind = classify(q.get("query", ""))
        if kind == "unknown":
            return self._send({"status": "error", "error": "unknown query"}, 400)
        labels = lambda vm: {"vm": vm, "instance": f"{vm}:9100", "job": "node"}
        if kind == "jobs":
            t = float(q.get("time", time.time()))
            return self._send({"status": "success", "data": {"resultType": "vector", "result": job_result(q["query"], t)}})
        if url.path == "/api/v1/query":
            t = float(q.get("time", time.time()))
            result = []
            for vm in VMS:
                if kind != "up" and not is_up(vm, t):
                    continue
                result.append({"metric": labels(vm), "value": [t, str(value(kind, vm, t))]})
            return self._send({"status": "success", "data": {"resultType": "vector", "result": result}})
        if url.path == "/api/v1/query_range":
            start, end, step = float(q["start"]), float(q["end"]), float(q["step"])
            result = []
            for vm in VMS:
                values = []
                t = start
                while t <= end + 1e-9:
                    if kind == "up" or is_up(vm, t):
                        values.append([t, str(value(kind, vm, t))])
                    t += step
                result.append({"metric": labels(vm), "values": values})
            return self._send({"status": "success", "data": {"resultType": "matrix", "result": result}})
        self._send({"status": "error", "error": "not found"}, 404)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9090)
    args = ap.parse_args()
    print(f"fake Prometheus on http://{args.host}:{args.port}")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
