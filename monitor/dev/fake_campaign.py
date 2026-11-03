#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "comparison_output"
FAMILIES = {"latency": ("edge", "fog", "cloud"), "outage": ("fog", "cloud")}
STATUSES = ["ok", "ok", "ok", "ok", "invalid", "incomplete", "ok", "failed", "interrupted", "ok"]


def write_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temporary, path)


def write_runs(data_dir: Path, now: float) -> list[str]:
    plan = []
    index = 0
    for family, arches in FAMILIES.items():
        for rep in (1, 2):
            for arch in arches:
                run_id = f"{family}-{arch}-rural-n100-i5-k{rep:02d}"
                plan.append(run_id)
                index += 1
                if rep == 2 and arch == "cloud":
                    continue
                status = STATUSES[index % len(STATUSES)]
                start = now - 7200 + index * 700
                write_atomic(data_dir / "pilot" / run_id / "meta.json", {
                    "format": 1, "run_id": run_id, "status": status,
                    "error": None if status in ("ok", "incomplete") else f"{status}: broker connection open at warm-up end",
                    "gaps": [{"kind": "missing_container", "detail": "fog/decision/cpu_cores"}] if status == "incomplete" else [],
                    "condition": {"experiment": family, "rep": rep, "arch": arch, "profile": "rural", "devices": 100,
                                  "outage_s": 120 if family == "outage" else 0, "store_forward": True},
                    "clock_offset": {"max_abs_offset_ms": round(0.2 + index * 0.07, 3)},
                    "store_forward_check": {"ok": status != "invalid"},
                    "profile_check": {"ok": True},
                    "phases": {"versions": start, "measure": start + 60, "finished": start + 660},
                })
    write_atomic(data_dir / "pilot" / "campaign.json", {"format": 1, "matrix": "pilot", "plan": plan})
    return plan


def current(now: float, started: float, cycle: float, outage: bool) -> dict:
    elapsed = (now - started) % cycle
    if outage and cycle * 0.5 < elapsed < cycle * 0.7:
        phase, begin, end = "outage", cycle * 0.5, cycle * 0.7
    else:
        phase, begin, end = "measure", 0.0, cycle
    return {
        "phase": phase, "run_id": "outage-cloud-rural-n100-i5-o120-sf1-k02", "family": "outage",
        "condition": {"arch": "cloud", "profile": "rural", "devices": 100, "outage_s": 120, "store_forward": True},
        "round": 2, "phase_started_at": now - elapsed + begin, "phase_ends_at": now - elapsed + end,
        "done": 8, "total": 10, "eta_s": 1500, "placement": "cloud", "profile": "rural",
        "wan_state": "down" if phase == "outage" else "up", "updated_at": now,
    }


def windows(now: float, down: tuple[float, float]) -> list[dict]:
    out = []
    for i in range(90, 0, -1):
        t = now - i * 10
        off = down[0] <= t <= down[1]
        n = 0 if off else random.randint(180, 200)
        out.append({"t": t, "n_results": n, "n_expected": 200, "p50_ms": None if off else round(random.uniform(180, 220), 1),
                    "p95_ms": None if off else round(random.uniform(320, 380), 1),
                    "queue_len": random.randint(100, 400) if off else 0, "decision_cpu": round(random.uniform(8, 16), 1)})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write fake orchestrator files and analysis output for the panel")
    parser.add_argument("--root", required=True, help="folder that receives state/, data/ and analysis/")
    parser.add_argument("--mode", choices=("idle", "running", "stale"), default="running")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)

    root = Path(args.root)
    now = time.time()
    write_runs(root / "data", now)
    analysis = root / "analysis" / "fixture"
    if analysis.exists():
        shutil.rmtree(analysis)
    shutil.copytree(FIXTURE, analysis)
    state = root / "state"
    state.mkdir(parents=True, exist_ok=True)
    if args.mode == "idle":
        (state / "current.json").unlink(missing_ok=True)
        (state / "live.json").unlink(missing_ok=True)
        return 0
    started = now - 300
    while True:
        now = time.time()
        body = current(now, started, 600, True)
        if args.mode == "stale":
            body["updated_at"] = now - 600
        write_atomic(state / "current.json", body)
        write_atomic(state / "live.json", {"run_id": body["run_id"], "windows": windows(now, (now - 400, now - 280))})
        if args.once:
            return 0
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
