#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

MONITOR = Path(__file__).resolve().parent.parent
SCENARIO_DIR = MONITOR / "dev" / "scenarios"
TOPOLOGY_FILE = MONITOR / "app" / "topology.json"
PLACEMENT_JOBS = ("decision", "gateway", "vsensors")


def load_scenario(name: str) -> dict[str, Any]:
    path = SCENARIO_DIR / f"{name}.json"
    if not path.is_file() or path.parent != SCENARIO_DIR:
        raise SystemExit(f"unknown scenario {name!r}; choose from {sorted(p.stem for p in SCENARIO_DIR.glob('*.json'))}")
    return json.loads(path.read_text(encoding="utf-8"))


def up_rows(topology: dict[str, Any], scenario: dict[str, Any], now: float) -> list[dict[str, Any]]:
    placement = scenario.get("placement_running")
    services = (topology.get("placement") or {}).get("services", {}).get(placement or "", {})
    down = {tuple(item) for item in scenario.get("down", [])}
    hub = (topology.get("hub") or {}).get("name") or "hub"
    rows = []
    for job, vms in (topology.get("jobs") or {}).items():
        for vm in vms:
            if vm == hub:
                up = bool(scenario["hub"]["up"]) and job not in PLACEMENT_JOBS or (
                    bool(scenario["hub"]["up"]) and job in services.get(vm, []))
            elif job in PLACEMENT_JOBS:
                up = job in services.get(vm, [])
            elif job == "cadvisor":
                up = placement is not None
            else:
                up = True
            if (job, vm) in down or ("node", vm) in down:
                up = False
            rows.append({"metric": {"job": job, "vm": vm, "role": vm, "instance": f"{vm}:0"},
                         "value": [now, "1" if up else "0"]})
    return rows


def prom_answer(topology: dict[str, Any], scenario: dict[str, Any], path: str, params: dict[str, str],
                now: float) -> dict[str, Any] | None:
    if path == "/api/v1/alerts":
        return {"status": "success", "data": {"alerts": scenario.get("alerts", [])}}
    query = params.get("query", "")
    if path == "/api/v1/query" and query == "up":
        return {"status": "success", "data": {"resultType": "vector", "result": up_rows(topology, scenario, now)}}
    if path == "/api/v1/query" and query.startswith("max_over_time(up"):
        result = [{"metric": {"vm": "hub"}, "value": [now, "1"]}] if scenario["hub"]["history"] else []
        return {"status": "success", "data": {"resultType": "vector", "result": result}}
    running = scenario.get("placement_running") is not None
    down = (scenario.get("current") or {}).get("wan_state") == "down"
    if path == "/api/v1/query" and "agri_router_profile_info" in query:
        profile = scenario.get("router_profile") or (scenario.get("current") or {}).get("profile") or "clear"
        return {"status": "success", "data": {"resultType": "vector", "result": [{"metric": {"profile": profile}, "value": [now, "1"]}]}}
    if path == "/api/v1/query" and ("agri_wan_" in query or "agri_lt:wan" in query):
        if "sum by (iface)" in query:
            value = "0" if down or not running else "52000"
            result = [{"metric": {"iface": iface}, "value": [now, value]} for iface in ("wan-a", "wan-b")]
        else:
            result = [{"metric": {"__name__": f"agri_wan_{d}_bytes_total", "iface": iface, "direction": d},
                       "value": [now, "0" if down or not running else str(rate)]}
                      for iface, d, rate in wan_rows()]
        return {"status": "success", "data": {"resultType": "vector", "result": result}}
    if path == "/api/v1/query_range" and ("agri_wan_" in query or "agri_lt:wan" in query):
        start, end, step = (float(params[k]) for k in ("start", "end", "step"))
        result = []
        for iface, d, rate in wan_rows():
            values = []
            t = start
            while t <= end:
                wave = 1 + 0.25 * math.sin(t / 300 + len(iface) + len(d))
                values.append([t, str(0 if (down and t > end - 120) or not running and t > end - 600 else round(rate * wave))])
                t += step
            result.append({"metric": {"__name__": f"agri_wan_{d}_bytes_total", "iface": iface, "direction": d}, "values": values})
        return {"status": "success", "data": {"resultType": "matrix", "result": result}}
    if path == "/api/v1/query_range" and query.startswith("ALERTS"):
        start, end, step = (float(params[k]) for k in ("start", "end", "step"))
        result = []
        for item in scenario.get("history", []):
            first = end - item["ago_s"]
            last = first + item["duration_s"] if item.get("duration_s") else end
            values = [[t, "1"] for t in range(int(first), int(min(last, end)) + 1, int(step))]
            result.append({"metric": {"alertname": item["name"], "severity": item["severity"], "vm": item["vm"],
                                      "alertstate": "firing"}, "values": values})
        return {"status": "success", "data": {"resultType": "matrix", "result": result}}
    resource = resource_answer(topology, path, query, params, now)
    if resource is not None:
        return resource
    anomalies = scenario.get("anomalies") or {}
    for name, key in (("decision_anomalies_total", "detected"), ("vs_anomalies_injected_total", "injected")):
        if path == "/api/v1/query" and name in query:
            result = [{"metric": {}, "value": [now, str(anomalies[key])]}] if key in anomalies else []
            return {"status": "success", "data": {"resultType": "vector", "result": result}}
    if path == "/api/v1/query" and query.startswith('{__name__=~"nodewatch_'):
        result = []
        for target, node in (scenario.get("nodewatch") or {}).items():
            result.append({"metric": {"__name__": "nodewatch_node_up", "target": target}, "value": [now, str(node["up"])]})
            result.append({"metric": {"__name__": "nodewatch_last_seen_timestamp_seconds", "target": target},
                           "value": [now, str(now - node["age_s"])]})
        return {"status": "success", "data": {"resultType": "vector", "result": result}}
    return None


SIZING = {"access": (1, 1), "monitoring": (2, 4), "cloud": (4, 8), "fog": (2, 4), "router": (1, 1), "edge": (1, 1)}
DISK_GB = {"access": 20, "monitoring": 40, "cloud": 40, "fog": 30, "router": 20, "edge": 20}
HOT = {"fog": {"ram": 0.93}, "edge1": {"disk": 0.88}}


def resource_rows(topology: dict[str, Any], now: float) -> dict[str, dict[str, float]]:
    rows: dict[str, dict[str, float]] = {}
    for node in topology.get("nodes") or []:
        if node.get("kind") != "vm":
            continue
        name, role = node["name"], node["role"]
        cores, ram_gb = SIZING.get(role, (1, 1))
        seed = sum(map(ord, name))
        ram_used = HOT.get(name, {}).get("ram", 0.35 + (seed % 30) / 100)
        disk_used = HOT.get(name, {}).get("disk", 0.30 + (seed % 25) / 100)
        rows[name] = {
            "load1": round(cores * (0.2 + (seed % 50) / 100), 2), "cores": cores,
            "mem_total": ram_gb * 1e9, "mem_avail": ram_gb * 1e9 * (1 - ram_used),
            "root_size": DISK_GB.get(role, 20) * 1e9, "root_avail": DISK_GB.get(role, 20) * 1e9 * (1 - disk_used),
            "boot": now - 3600 * (20 + seed % 200), "ram_pct": ram_used * 100,
        }
    return rows


RESOURCE_MATCH = (("node_load1", "load1"), ("count by (vm, instance) (node_cpu", "cores"), ("100 * (1 - max by", "ram_pct"), ("100 * (1 - node_memory_MemAvailable", "ram_pct"),
                  ("MemTotal_bytes{job=\"node\"})", "mem_total"), ("MemAvailable_bytes{job=\"node\"})", "mem_avail"),
                  ("node_filesystem_size_bytes{job=\"node\",mountpoint", "root_size"),
                  ("node_filesystem_avail_bytes{job=\"node\",mountpoint", "root_avail"), ("node_boot_time_seconds", "boot"))


def resource_answer(topology: dict[str, Any], path: str, query: str, params: dict[str, str], now: float) -> dict[str, Any] | None:
    key = next((k for needle, k in RESOURCE_MATCH if needle in query), None)
    if key is None:
        return None
    rows = resource_rows(topology, now)
    if path == "/api/v1/query_range":
        start, end, step = (float(params[k]) for k in ("start", "end", "step"))
        result = []
        for vm, row in rows.items():
            values, t = [], start
            while t <= end:
                values.append([t, str(round(row[key] + 3 * math.sin(t / 120 + len(vm)), 2))])
                t += step
            result.append({"metric": {"vm": vm}, "values": values})
        return {"status": "success", "data": {"resultType": "matrix", "result": result}}
    result = [{"metric": {"vm": vm}, "value": [now, str(row[key])]} for vm, row in rows.items()]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def wan_rows() -> list[tuple[str, str, int]]:
    return [("wan-a", "tx", 52000), ("wan-a", "rx", 9000), ("wan-b", "tx", 48000), ("wan-b", "rx", 8500)]


def live_of(scenario: dict[str, Any], now: float) -> dict[str, Any] | None:
    spec = scenario.get("live")
    base = scenario.get("current")
    if not spec or not base:
        return None
    count = int(spec.get("minutes", 10)) * 6
    outage_from = now - float(spec.get("outage_last_s", 0))
    windows = []
    queue = 0
    for i in range(count):
        t = now - (count - 1 - i) * 10.0
        wave = math.sin(i / 4.0)
        down = spec.get("outage_last_s") and t > outage_from
        queue = queue + 140 if down else max(0, queue - 400)
        expected = 120
        windows.append({
            "t": t,
            "n_results": round(expected * (0.35 if down else 0.97 + 0.02 * wave)),
            "n_expected": expected,
            "p50_ms": round(84 + 6 * wave + (40 if down else 0), 1),
            "p95_ms": round(212 + 18 * wave + (380 if down else 0), 1),
            "queue_len": queue,
            "decision_cpu": round(0.38 + 0.05 * wave, 3),
        })
    return {"run_id": base.get("run_id"), "windows": windows}


def write_live(state_dir: Path, live: dict[str, Any] | None) -> None:
    path = state_dir / "live.json"
    if live is None:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(live), encoding="utf-8")
    os.replace(temporary, path)


def current_of(scenario: dict[str, Any], now: float) -> dict[str, Any] | None:
    base = scenario.get("current")
    if not base:
        return None
    current = {key: value for key, value in base.items() if key not in ("phase_duration_s", "outage_s")}
    duration = float(base.get("phase_duration_s", 600))
    current.setdefault("phase_started_at", now - duration / 3)
    current["phase_ends_at"] = current["phase_started_at"] + duration
    current["updated_at"] = now
    current["condition"] = {"arch": base.get("placement"), "profile": base.get("profile"), "devices": 10,
                            "outage_s": base.get("outage_s", 0), "store_forward": True}
    return current


def write_current(state_dir: Path, current: dict[str, Any] | None) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "current.json"
    if current is None:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(current), encoding="utf-8")
    os.replace(temporary, path)


def serve_prometheus(topology: dict[str, Any], scenario: dict[str, Any], port: int) -> ThreadingHTTPServer:
    sys.path.insert(0, str(MONITOR / "dev"))
    import fake_prom

    class Handler(fake_prom.Handler):
        def do_GET(self):
            url = urlparse(self.path)
            params = {key: values[0] for key, values in parse_qs(url.query).items()}
            answer = prom_answer(topology, scenario, url.path, params, float(params.get("time", time.time())))
            if answer is not None:
                return self._send(answer)
            return super().do_GET()

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def progress_of(scenario: dict[str, Any], started: float, now: float) -> dict[str, Any] | None:
    spec = scenario.get("progress")
    if not spec:
        return None
    meta = dict(spec.get("meta") or {})
    meta["phases"] = {name: started + offset for name, offset in (meta.get("phases") or {}).items()}
    operator = spec.get("operator")
    error = spec.get("last_error")
    eta = spec.get("eta") or {}
    return {
        "format": 1,
        "target": spec.get("target", "virtual"),
        "run_id": spec.get("run_id"),
        "planned": spec.get("planned") or [],
        "meta": meta,
        "operator": None if not operator else {"text": operator["text"], "since": started + operator.get("since_offset", 0)},
        "last_error": None if not error else {"kind": error.get("kind", "campaign"), "message": error["message"], "at": started + error.get("at_offset", 0)},
        "eta": {key: (started + value if key in ("phase_end", "run_end", "campaign_end") else value) for key, value in eta.items()},
        "campaign": spec.get("campaign") or {},
        "updated_at": now,
    }


def keep_state_fresh(scenario: dict[str, Any], state_dir: Path, stop: threading.Event) -> None:
    started = time.time()
    while not stop.is_set():
        current = current_of(scenario, time.time())
        if current is not None:
            current["phase_started_at"] = started - float(scenario["current"].get("phase_duration_s", 600)) / 3
            current["phase_ends_at"] = current["phase_started_at"] + float(scenario["current"].get("phase_duration_s", 600))
        write_current(state_dir, current)
        write_live(state_dir, live_of(scenario, time.time()))
        progress = progress_of(scenario, started, time.time())
        if progress is not None:
            (state_dir / "progress.json").write_text(json.dumps(progress), encoding="utf-8")
        stop.wait(5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the panel against a recorded scenario, without VMs or brokers")
    parser.add_argument("--scenario", default="idle")
    parser.add_argument("--root", default=str(MONITOR / ".demo"))
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--prom-port", type=int, default=9091)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--campaign", action="store_true", help="seed run meta.json files and the analysis fixture with dev/fake_campaign.py")
    args = parser.parse_args(argv)
    if args.list:
        for path in sorted(SCENARIO_DIR.glob("*.json")):
            print(f"{path.stem:20} {json.loads(path.read_text(encoding='utf-8'))['description']}")
        return 0
    scenario = load_scenario(args.scenario)
    topology = json.loads(TOPOLOGY_FILE.read_text(encoding="utf-8"))
    root = Path(args.root).resolve()
    state_dir = root / args.scenario / "state"
    for folder in (state_dir, root / args.scenario / "data", root / args.scenario / "analysis"):
        folder.mkdir(parents=True, exist_ok=True)
    db_path = root / args.scenario / "monitor.db"
    db_path.unlink(missing_ok=True)
    sys.path.insert(0, str(MONITOR))
    sys.path.insert(0, str(MONITOR.parent / "services" / "common"))
    from app.auth import hash_password
    from app.db import Database

    password = secrets.token_urlsafe(12)
    Database(db_path).set_user("demo", hash_password(password))
    field = scenario.get("field")
    if field:
        subprocess.run([sys.executable, str(MONITOR / "dev" / "fake_field.py"), "--db", str(db_path),
                        "--backfill", field.get("backfill", "2h"), "--outage-every", "0", "--step", str(field.get("step", 1))],
                       cwd=MONITOR, env={**os.environ, "PYTHONPATH": os.pathsep.join(
                           [str(MONITOR), str(MONITOR.parent / "services" / "common")])}, check=True)
    if args.campaign:
        subprocess.run([sys.executable, str(MONITOR / "dev" / "fake_campaign.py"), "--root", str(root / args.scenario), "--mode", "idle"],
                       cwd=MONITOR, check=True)
    (root / "login.txt").write_text(f"demo\n{password}\n", encoding="utf-8")
    first_days = scenario.get("first_days") or {}
    sys.path.insert(0, str(MONITOR / "dev"))
    import fake_prom
    fake_prom.FIRST_DAYS.update({"raw": float(first_days.get("raw", 15)), "summary": float(first_days.get("summary", 20))})
    serve_prometheus(topology, scenario, args.prom_port)
    stop = threading.Event()
    threading.Thread(target=keep_state_fresh, args=(scenario, state_dir, stop), daemon=True).start()
    env = {
        **os.environ,
        "SESSION_SECRET": secrets.token_urlsafe(48),
        "PROMETHEUS_URL": f"http://127.0.0.1:{args.prom_port}",
        "PROMETHEUS_LT_URL": f"http://127.0.0.1:{args.prom_port}",
        "COOKIE_SECURE": "off",
        "DB_PATH": str(db_path),
        "EXPERIMENT_STATE_DIR": str(state_dir),
        "RUN_DATA_DIR": str(root / args.scenario / "data"),
        "ANALYSIS_OUTPUT_DIR": str(root / args.scenario / "analysis"),
        "INTERNAL_BIND": "127.0.0.1",
        "INTERNAL_PORT": "0",
        "PYTHONPATH": os.pathsep.join([str(MONITOR), str(MONITOR.parent / "services" / "common")]),
    }
    for key in [key for key in env if key.endswith("_MQTT_HOST")]:
        env[key] = ""
    print(f"scenario {args.scenario}: http://127.0.0.1:{args.port}/  login in {root / 'login.txt'}", flush=True)
    command = [sys.executable, "-m", "uvicorn", "--factory", "app.main:app_factory", "--host", "127.0.0.1",
               "--port", str(args.port), "--no-server-header"]
    try:
        return subprocess.run(command, cwd=MONITOR, env=env).returncode
    except KeyboardInterrupt:
        return 0
    finally:
        stop.set()


if __name__ == "__main__":
    sys.exit(main())
