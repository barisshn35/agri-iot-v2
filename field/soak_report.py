#!/usr/bin/env python3
from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

HEARTBEAT_S = 10.0
DISCONNECT_FACTOR = 3.0
NODES = ("n1", "n2")
OFFSET_LIMIT_MS = 1.0


def read_env(folder: Path) -> dict[str, str]:
    values = {}
    path = folder / "soak.env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
    return values


def read_status(folder: Path) -> dict[str, list[tuple[float, dict[str, Any]]]]:
    messages: dict[str, list[tuple[float, dict[str, Any]]]] = {node: [] for node in NODES}
    path = folder / "status.log"
    if not path.exists():
        return messages
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(" ", 2)
        if len(parts) != 3:
            continue
        node = parts[1].rsplit("/", 1)[-1]
        if node not in messages:
            continue
        try:
            moment = float(parts[0])
            payload = json.loads(parts[2])
        except ValueError:
            continue
        if isinstance(payload, dict):
            messages[node].append((moment, payload))
    return messages


def node_summary(items: list[tuple[float, dict[str, Any]]], start: float, end: float) -> dict[str, Any]:
    beats = sorted(moment for moment, payload in items if "event" not in payload)
    events = [payload for _, payload in items if payload.get("event") == "link_lost"]
    uptimes = [payload.get("uptime_s") for _, payload in sorted(items, key=lambda item: item[0]) if "event" not in payload and isinstance(payload.get("uptime_s"), (int, float))]
    boots = sum(1 for before, after in zip(uptimes, uptimes[1:]) if after < before)
    limit = HEARTBEAT_S * DISCONNECT_FACTOR
    edges = [start, *beats, end] if beats else [start, end]
    gaps = [after - before for before, after in zip(edges, edges[1:])]
    disconnects = [gap for gap in gaps[1:-1] if gap > limit]
    return {
        "heartbeats": len(beats),
        "expected": int((end - start) // HEARTBEAT_S),
        "disconnects": len(disconnects),
        "reconnects": len(disconnects),
        "link_lost_events": len(events),
        "boots": boots,
        "longest_gap_s": round(max(gaps), 1) if gaps else None,
        "down_s": round(sum(gap for gap in gaps if gap > limit), 1),
        "first_s": round(beats[0] - start, 1) if beats else None,
        "ps_modes": sorted({str(payload.get("wifi_ps")) for _, payload in items if "wifi_ps" in payload}),
    }


def read_samples(folder: Path) -> list[dict[str, str]]:
    path = folder / "samples.csv"
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def number(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def clock_summary(samples: list[dict[str, str]]) -> dict[str, Any]:
    offsets = [value for value in (number(row.get("chrony_offset_ms")) for row in samples) if value is not None]
    unsynced = sum(1 for row in samples if row.get("chrony_leap") not in ("Normal",) or number(row.get("chrony_offset_ms")) is None)
    return {"samples": len(samples), "read": len(offsets), "max_abs_ms": round(max(abs(value) for value in offsets), 3) if offsets else None,
            "mean_ms": round(sum(offsets) / len(offsets), 3) if offsets else None, "drift_ms": round(offsets[-1] - offsets[0], 3) if len(offsets) > 1 else None,
            "over_limit": sum(1 for value in offsets if abs(value) > OFFSET_LIMIT_MS), "unsynced": unsynced}


def ap_summary(samples: list[dict[str, str]], checked: bool) -> dict[str, Any]:
    if not checked:
        return {"checked": False}
    unreachable = sum(1 for row in samples if row.get("ap_rc") not in ("0",))
    not_running = sum(1 for row in samples if row.get("ap_rc") == "0" and row.get("ap_wlan_running") != "true")
    stations = [int(row["stations"]) for row in samples if row.get("stations_rc") == "0" and str(row.get("stations", "")).isdigit()]
    return {"checked": True, "samples": len(samples), "unreachable": unreachable, "unreachable_pct": round(100.0 * unreachable / len(samples), 2) if samples else None,
            "wlan_not_running": not_running, "fewer_than_two_stations": sum(1 for count in stations if count < 2), "min_stations": min(stations) if stations else None}


def power_summary(folder: Path, run_id: str) -> dict[str, Any]:
    path = folder / f"{run_id}.csv"
    script = Path(__file__).resolve().parent / "hub-power.py"
    spec = importlib.util.spec_from_file_location("hub_power", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not path.exists():
        return {"samples": 0, "missing_ratio": None, "mean_w": None, "sources": []}
    return module.summarize(path)


def report(folder: Path) -> str:
    env = read_env(folder)
    start = float(env.get("started", "0") or 0)
    end = float(env.get("ended", "0") or 0)
    status = read_status(folder)
    if not end:
        end = max([moment for items in status.values() for moment, _ in items] or [start])
    samples = read_samples(folder)
    nodes = {node: node_summary(status[node], start, end) for node in NODES}
    clock = clock_summary(samples)
    ap = ap_summary(samples, env.get("check_ap", "1") == "1")
    power = power_summary(folder, env.get("run_id", ""))
    hours = (end - start) / 3600 if end > start else 0.0
    problems = []
    for node, summary in nodes.items():
        if summary["disconnects"]:
            problems.append(f"{node}: {summary['disconnects']} disconnects, longest gap {summary['longest_gap_s']} s")
        if summary["boots"]:
            problems.append(f"{node}: {summary['boots']} reboots")
        if summary["ps_modes"] and summary["ps_modes"] != ["none"]:
            problems.append(f"{node}: power save {', '.join(summary['ps_modes'])}")
    if clock["over_limit"] or clock["unsynced"]:
        problems.append(f"clock: {clock['over_limit']} samples above {OFFSET_LIMIT_MS} ms, {clock['unsynced']} unsynced")
    if ap.get("unreachable"):
        problems.append(f"MikroTik: {ap['unreachable']} unreachable samples ({ap['unreachable_pct']} %)")
    if power.get("missing_ratio") not in (None, 0, 0.0):
        problems.append(f"hub power: missing ratio {power['missing_ratio']}")
    lines = [f"# Soak test {env.get('run_id', folder.name)}", "",
             f"Host {env.get('hostname', '?')}, {hours:.2f} h, one sample every {env.get('interval_s', '?')} s.", "",
             "## Verdict", "", "PASS: no disconnect, reboot, clock or AP problem" if not problems else "CHECK: " + "; ".join(problems), "",
             "## Nodes", "", "| Node | Heartbeats | Expected | Disconnects | Reconnects | link_lost | Reboots | Longest gap s | Down s | wifi_ps |", "|---|---|---|---|---|---|---|---|---|---|"]
    for node, summary in nodes.items():
        lines.append(f"| {node} | {summary['heartbeats']} | {summary['expected']} | {summary['disconnects']} | {summary['reconnects']} | {summary['link_lost_events']} | {summary['boots']} | "
                     f"{summary['longest_gap_s']} | {summary['down_s']} | {', '.join(summary['ps_modes']) or '-'} |")
    lines += ["", f"A disconnect is a heartbeat gap above {HEARTBEAT_S * DISCONNECT_FACTOR:.0f} s; the next heartbeat is its reconnect.", "",
              "## Clock (chrony on the hub)", "",
              f"{clock['read']} of {clock['samples']} samples read; max |offset| {clock['max_abs_ms']} ms, mean {clock['mean_ms']} ms, drift {clock['drift_ms']} ms, "
              f"{clock['over_limit']} above {OFFSET_LIMIT_MS} ms, {clock['unsynced']} unsynced.", "",
              "## MikroTik", ""]
    if ap["checked"]:
        lines.append(f"{ap['unreachable']} of {ap['samples']} samples unreachable ({ap['unreachable_pct']} %), Wi-Fi not running {ap['wlan_not_running']}, "
                     f"fewer than two stations {ap['fewer_than_two_stations']}, at least {ap['min_stations']} stations.")
    else:
        lines.append("not checked (--no-ap)")
    lines += ["", "## Hub power", "",
              f"{power.get('samples', 0)} samples from {', '.join(power.get('sources') or []) or 'no source'}, missing ratio {power.get('missing_ratio')}, mean {power.get('mean_w')} W "
              f"({power.get('preferred')})" + (f", absent: {power.get('absent')}" if power.get("absent") else "") + "."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not Path(args[0]).is_dir():
        print("usage: soak_report.py <soak folder>", file=sys.stderr)
        return 2
    sys.stdout.write(report(Path(args[0])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
