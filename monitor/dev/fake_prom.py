#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

VMS = ["edge1", "fog", "router", "cloud", "monitoring"]
BASE = {"edge1": 22, "fog": 35, "router": 8, "cloud": 48, "monitoring": 15}


def is_up(vm: str, t: float) -> bool:
    return not (vm == "router" and (t % 1200) < 180)


def value(kind: str, vm: str, t: float) -> float:
    b = BASE[vm]
    phase = sum(map(ord, vm)) % 100
    if kind == "cpu":
        return max(0.5, min(99, b + 12 * math.sin(t / 300 + phase) + 6 * math.sin(t / 37 + phase)))
    if kind == "ram":
        return max(5, min(97, 30 + b / 2 + 5 * math.sin(t / 900 + phase)))
    if kind == "net_tx":
        return max(0.0, (b * 4000) * (1.2 + math.sin(t / 120 + phase)))
    if kind == "net_rx":
        return max(0.0, (b * 6000) * (1.2 + math.cos(t / 150 + phase)))
    return 1.0 if is_up(vm, t) else 0.0


JOBS = {"node": 5, "cadvisor": 4, "mosquitto-exporter": 2, "decision": 2, "gateway": 2, "vsensors": 2, "nodewatch": 1}


def job_result(query: str, t: float) -> list[dict]:
    down = 0 if (t % 600) > 60 else 1
    result = []
    for job, total in JOBS.items():
        value = total if query.startswith("count") or job != "decision" else total - down
        result.append({"metric": {"job": job}, "value": [t, str(value)]})
    return result


def classify(query: str) -> str:
    if "by (job)" in query:
        return "jobs"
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
