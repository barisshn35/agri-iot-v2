#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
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
    return None


def current_of(scenario: dict[str, Any], now: float) -> dict[str, Any] | None:
    base = scenario.get("current")
    if not base:
        return None
    current = {key: value for key, value in base.items() if key != "phase_duration_s"}
    duration = float(base.get("phase_duration_s", 600))
    current.setdefault("phase_started_at", now - duration / 3)
    current["phase_ends_at"] = current["phase_started_at"] + duration
    current["updated_at"] = now
    current["condition"] = {"arch": base.get("placement"), "profile": base.get("profile"), "devices": 10,
                            "outage_s": 0, "store_forward": True}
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


def keep_state_fresh(scenario: dict[str, Any], state_dir: Path, stop: threading.Event) -> None:
    started = time.time()
    while not stop.is_set():
        current = current_of(scenario, time.time())
        if current is not None:
            current["phase_started_at"] = started - float(scenario["current"].get("phase_duration_s", 600)) / 3
            current["phase_ends_at"] = current["phase_started_at"] + float(scenario["current"].get("phase_duration_s", 600))
        write_current(state_dir, current)
        stop.wait(5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the panel against a recorded scenario, without VMs or brokers")
    parser.add_argument("--scenario", default="idle")
    parser.add_argument("--root", default=str(MONITOR / ".demo"))
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--prom-port", type=int, default=9091)
    parser.add_argument("--list", action="store_true")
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
    (root / "login.txt").write_text(f"demo\n{password}\n", encoding="utf-8")
    serve_prometheus(topology, scenario, args.prom_port)
    stop = threading.Event()
    threading.Thread(target=keep_state_fresh, args=(scenario, state_dir, stop), daemon=True).start()
    env = {
        **os.environ,
        "SESSION_SECRET": secrets.token_urlsafe(48),
        "PROMETHEUS_URL": f"http://127.0.0.1:{args.prom_port}",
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
