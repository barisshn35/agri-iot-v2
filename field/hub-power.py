#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import signal
import sys
import time
from pathlib import Path
from typing import Any

SYSFS = Path(os.environ.get("HUB_POWER_SYSFS", "/sys"))
OUT_DIR = Path(os.environ.get("HUB_POWER_DIR", str(Path.home() / ".local" / "share" / "agri-iot" / "hub-power")))
COLUMNS = ["ts", "battery_w", "battery_status", "battery_pct", "rapl_j", "rapl_w", "missing"]
RE_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,47}")
PACKAGE_ZONE = re.compile(r"intel-rapl:\d+")


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def read_int(path: Path) -> int | None:
    text = read_text(path)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def batteries() -> list[Path]:
    root = SYSFS / "class" / "power_supply"
    if not root.is_dir():
        return []
    return sorted(path for path in root.iterdir() if path.name.startswith("BAT") and read_text(path / "type") in (None, "Battery"))


def rapl_zones() -> list[Path]:
    root = SYSFS / "class" / "powercap"
    if not root.is_dir():
        return []
    return sorted(path for path in root.iterdir() if PACKAGE_ZONE.fullmatch(path.name) and (path / "energy_uj").exists())


def battery_watts(path: Path) -> float | None:
    power = read_int(path / "power_now")
    if power is not None:
        return power / 1e6
    current = read_int(path / "current_now")
    voltage = read_int(path / "voltage_now")
    if current is not None and voltage is not None:
        return current * voltage / 1e12
    return None


def battery_state() -> dict[str, Any]:
    found = batteries()
    if not found:
        return {"present": False, "status": None, "capacity_pct": None, "watts": None}
    path = found[0]
    return {"present": True, "name": path.name, "status": read_text(path / "status"), "capacity_pct": read_int(path / "capacity"), "watts": battery_watts(path)}


def rapl_delta_uj(before: int, after: int, max_range: int | None) -> int:
    delta = after - before
    if delta < 0 and max_range:
        delta += max_range
    return max(0, delta)


def sources() -> tuple[list[str], dict[str, str]]:
    used, absent = [], {}
    if batteries():
        used.append("battery")
    else:
        absent["battery"] = "no /sys/class/power_supply/BAT*"
    zones = rapl_zones()
    if not zones:
        absent["rapl"] = "no /sys/class/powercap/intel-rapl:N package zone"
    elif any(read_int(zone / "energy_uj") is None for zone in zones):
        absent["rapl"] = "energy_uj is not readable, run prepare-hub.sh with --orchestrator-user to join agri-power"
    else:
        used.append("rapl")
    return used, absent


class Recorder:
    def __init__(self, out: Path, interval_s: float):
        self.out = out
        self.interval_s = interval_s
        self.used, self.absent = sources()
        self.zones = rapl_zones() if "rapl" in self.used else []
        self.ranges = {zone: read_int(zone / "max_energy_range_uj") for zone in self.zones}
        self.last = {zone: read_int(zone / "energy_uj") for zone in self.zones}
        self.last_ts = time.time()
        self.rapl_j = 0.0
        self.stop = False

    def sample(self) -> dict[str, Any]:
        now = time.time()
        row: dict[str, Any] = {"ts": round(now, 3), "battery_w": "", "battery_status": "", "battery_pct": "", "rapl_j": "", "rapl_w": "", "missing": 0}
        if "battery" in self.used:
            state = battery_state()
            if state["watts"] is None:
                row["missing"] = 1
            else:
                row["battery_w"] = round(state["watts"], 4)
            row["battery_status"] = state["status"] or ""
            row["battery_pct"] = "" if state["capacity_pct"] is None else state["capacity_pct"]
        if self.zones:
            joules = 0.0
            for zone in self.zones:
                value = read_int(zone / "energy_uj")
                if value is None or self.last[zone] is None:
                    row["missing"] = 1
                    self.last[zone] = value
                    continue
                joules += rapl_delta_uj(self.last[zone], value, self.ranges[zone]) / 1e6
                self.last[zone] = value
            self.rapl_j += joules
            row["rapl_j"] = round(self.rapl_j, 4)
            span = now - self.last_ts
            row["rapl_w"] = round(joules / span, 4) if span > 0 else ""
        self.last_ts = now
        return row

    def run(self) -> None:
        self.out.parent.mkdir(parents=True, exist_ok=True)
        with self.out.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, COLUMNS)
            writer.writeheader()
            stream.flush()
            target = time.monotonic()
            while not self.stop:
                target += self.interval_s
                delay = target - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                if self.stop:
                    break
                writer.writerow(self.sample())
                stream.flush()


def summarize(path: Path, interval_s: float = 1.0) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
    except OSError as error:
        return {"sources": [], "absent": {"all": f"cannot read {path}: {error}"}, "samples": 0}
    used = [name for name, column in (("battery", "battery_w"), ("rapl", "rapl_j")) if any(row.get(column) for row in rows)]
    absent = {} if used else sources()[1]
    summary: dict[str, Any] = {"sources": used, "absent": absent, "samples": len(rows), "interval_s": interval_s}
    if not rows:
        summary.update(missing_ratio=1.0)
        return summary
    first, last = float(rows[0]["ts"]), float(rows[-1]["ts"])
    expected = max(len(rows), int(round((last - first) / interval_s)) + 1)
    flagged = sum(1 for row in rows if row["missing"] == "1")
    summary["start_ts"], summary["end_ts"] = first, last
    summary["missing_ratio"] = round((expected - len(rows) + flagged) / expected, 4)
    battery = [float(row["battery_w"]) for row in rows if row["battery_w"]]
    if battery:
        summary["battery_mean_w"] = round(sum(battery) / len(battery), 4)
        summary["battery_j"] = round(sum(battery) * interval_s, 2)
        levels = [int(row["battery_pct"]) for row in rows if row["battery_pct"]]
        summary["battery_start_pct"] = levels[0] if levels else None
        summary["battery_end_pct"] = levels[-1] if levels else None
        summary["battery_status"] = sorted({row["battery_status"] for row in rows if row["battery_status"]})
    rapl = [float(row["rapl_j"]) for row in rows if row["rapl_j"]]
    if rapl and last > first:
        summary["rapl_j"] = round(rapl[-1], 2)
        summary["rapl_mean_w"] = round((rapl[-1] - rapl[0]) / (last - first), 4)
    preferred = "battery" if "battery_mean_w" in summary else "rapl" if "rapl_mean_w" in summary else None
    summary["mean_w"] = summary.get(f"{preferred}_mean_w") if preferred else None
    summary["total_j"] = summary.get(f"{preferred}_j") if preferred else None
    summary["preferred"] = preferred
    return summary


def target(run_id: str) -> Path:
    if not RE_RUN_ID.fullmatch(run_id):
        raise SystemExit(f"error: bad run id {run_id!r}")
    return OUT_DIR / f"{run_id}.csv"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hub-power.py", description="Hub power from the battery and RAPL, one sample per interval")
    commands = parser.add_subparsers(dest="command", required=True)
    record = commands.add_parser("record")
    record.add_argument("--run-id", required=True)
    record.add_argument("--interval", type=float, default=1.0)
    record.add_argument("--seconds", type=float)
    show = commands.add_parser("show")
    show.add_argument("--run-id", required=True)
    show.add_argument("--interval", type=float, default=1.0)
    commands.add_parser("battery")
    commands.add_parser("sources")
    args = parser.parse_args(argv)
    if args.command == "battery":
        print(json.dumps(battery_state(), sort_keys=True))
        return 0
    if args.command == "sources":
        used, absent = sources()
        print(json.dumps({"sources": used, "absent": absent}, sort_keys=True))
        return 0
    path = target(args.run_id)
    if args.command == "show":
        if not path.exists():
            print(f"error: no {path}", file=sys.stderr)
            return 1
        sys.stdout.write(path.read_text(encoding="utf-8"))
        print("summary=" + json.dumps(summarize(path, args.interval), sort_keys=True))
        return 0
    if not 0.1 <= args.interval <= 60:
        print("error: --interval must be 0.1 to 60 s", file=sys.stderr)
        return 2
    recorder = Recorder(path, args.interval)
    if not recorder.used:
        print("summary=" + json.dumps({"sources": [], "absent": recorder.absent, "samples": 0}, sort_keys=True))
        return 0

    def finish(signum, frame):
        recorder.stop = True

    signal.signal(signal.SIGTERM, finish)
    signal.signal(signal.SIGINT, finish)
    if args.seconds:
        signal.signal(signal.SIGALRM, finish)
        signal.setitimer(signal.ITIMER_REAL, args.seconds)
    recorder.run()
    print("summary=" + json.dumps(summarize(path, args.interval), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
