#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROUTER_DIR = Path(__file__).resolve().parent.parent

RTT_TOLERANCE = 0.10
PING_COUNT = 1000
BASELINE_PING_COUNT = 100
WILSON_Z = 1.96
UDP_OFFER_FACTOR = 1.2
UDP_FLOOR_FACTOR = 0.9
UDP_MIN_SECONDS = 20
UDP_LEN = 1400
NO_LIMIT_UDP_BPS = 100_000_000

TIME_UNITS = {"us": 1e-3, "ms": 1.0, "s": 1000.0}
RATE_UNITS = {"bit": 1, "kbit": 1e3, "mbit": 1e6, "gbit": 1e9}
RE_PROFILE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
RE_TIME = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(us|ms|s)$")
RE_LOSS = re.compile(r"^([0-9]{1,2}(?:\.[0-9]+)?|100)%$")
RE_RATE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(bit|kbit|mbit|gbit)$")
RE_SSH_DEST = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*@?[A-Za-z0-9_.:-]*$")
RE_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.:-]{0,251}[A-Za-z0-9])?$")
RE_REMOTE_CMD = re.compile(r"^/[A-Za-z0-9_./-]+$")
CSV_FIELDS = ["profile", "metric", "target", "measured", "lower", "upper", "result"]
CSV_NAME = "testbed-validation.csv"


@dataclass(frozen=True)
class Profile:
    name: str
    delay_ms: float
    jitter_ms: float
    distribution: str | None
    loss_pct: float
    rate_bps: float | None


class ConfigError(ValueError):
    pass


def load_profiles(path: Path) -> tuple[dict[str, Profile], dict[str, str]]:
    profiles: dict[str, Profile] = {}
    aliases: dict[str, str] = {}
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        f = raw.split()
        if not f:
            continue
        where = f"{path}:{n}"
        if f[0] == "alias":
            if len(f) != 3 or not RE_PROFILE.match(f[1]) or not RE_PROFILE.match(f[2]) or f[1] == "clear":
                raise ConfigError(f"{where}: expected: alias <name> <profile>")
            aliases[f[1]] = f[2]
            continue
        if len(f) != 6:
            raise ConfigError(f"{where}: expected: name delay jitter distribution loss rate")
        name, delay, jitter, dist, loss, rate = f
        if not RE_PROFILE.match(name) or name == "clear":
            raise ConfigError(f"{where}: invalid profile name {name!r}")
        if name in profiles:
            raise ConfigError(f"{where}: duplicate profile {name}")
        m = RE_TIME.match(delay)
        if not m:
            raise ConfigError(f"{where}: invalid delay {delay!r}")
        delay_ms = float(m[1]) * TIME_UNITS[m[2]]
        jitter_ms = 0.0
        if jitter != "-":
            m = RE_TIME.match(jitter)
            if not m:
                raise ConfigError(f"{where}: invalid jitter {jitter!r}")
            jitter_ms = float(m[1]) * TIME_UNITS[m[2]]
        if dist not in ("-", "normal"):
            raise ConfigError(f"{where}: invalid distribution {dist!r}")
        if dist != "-" and jitter == "-":
            raise ConfigError(f"{where}: a distribution needs a jitter value")
        loss_pct = 0.0
        if loss != "-":
            m = RE_LOSS.match(loss)
            if not m:
                raise ConfigError(f"{where}: invalid loss {loss!r}")
            loss_pct = float(m[1])
        rate_bps = None
        if rate != "-":
            m = RE_RATE.match(rate)
            if not m:
                raise ConfigError(f"{where}: invalid rate {rate!r}")
            rate_bps = float(m[1]) * RATE_UNITS[m[2]]
        profiles[name] = Profile(name, delay_ms, jitter_ms, None if dist == "-" else dist, loss_pct, rate_bps)
    if not profiles:
        raise ConfigError(f"{path}: no profiles defined")
    for alias, target in aliases.items():
        if target not in profiles:
            raise ConfigError(f"{path}: alias {alias} points to unknown profile {target}")
        if alias in profiles:
            raise ConfigError(f"{path}: alias {alias} shadows a profile")
    return profiles, aliases


RE_PING_COUNT = re.compile(r"(\d+) packets transmitted, (\d+) (?:packets )?received")
RE_PING_RTT = re.compile(r"(?:rtt|round-trip) min/avg/max/(?:mdev|stddev) = ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms")


def parse_ping(text: str) -> dict:
    m = RE_PING_COUNT.search(text)
    if not m:
        raise ValueError("no ping summary found")
    sent, received = int(m[1]), int(m[2])
    if sent < 1:
        raise ValueError("no packets sent")
    out = {"sent": sent, "received": received,
           "loss_pct": 100.0 * (sent - received) / sent if sent else None,
           "min": None, "avg": None, "max": None, "mdev": None}
    r = RE_PING_RTT.search(text)
    if r:
        out.update(min=float(r[1]), avg=float(r[2]), max=float(r[3]), mdev=float(r[4]))
    return out


def _iperf_doc(text: str) -> dict:
    doc = json.loads(text)
    if doc.get("error"):
        raise ValueError(f"iperf3: {doc['error']}")
    if "end" not in doc:
        raise ValueError("iperf3: no 'end' section")
    return doc


def parse_iperf_udp(text: str) -> dict:
    end = _iperf_doc(text)["end"]
    s = end.get("sum") or {}
    rcv = end.get("sum_received") or {}
    lost_pct = rcv.get("lost_percent", s.get("lost_percent"))
    packets = rcv.get("packets", s.get("packets"))
    if lost_pct is None or packets is None:
        raise ValueError("iperf3: no UDP loss statistics")
    if rcv.get("bits_per_second") is not None:
        rx_bps = float(rcv["bits_per_second"])
    elif s.get("bits_per_second") is not None:
        rx_bps = float(s["bits_per_second"]) * (1.0 - float(lost_pct) / 100.0)
    else:
        raise ValueError("iperf3: no throughput")
    return {"packets": int(packets), "lost_pct": float(lost_pct), "rx_bps": rx_bps}


def rtt_bounds(delay_ms: float) -> tuple[float, float, float]:
    target = 2 * delay_ms
    return target, target * (1 - RTT_TOLERANCE), target * (1 + RTT_TOLERANCE)


def mdev_target(jitter_ms: float, distribution: str | None) -> float | None:
    if jitter_ms <= 0:
        return None
    sigma = jitter_ms if distribution == "normal" else jitter_ms / math.sqrt(3)
    return math.sqrt(2) * sigma


def round_trip_loss(one_way: float) -> float:
    return 1 - (1 - one_way) ** 2


def wilson_interval(q: float, n: int, z: float = WILSON_Z) -> tuple[float, float]:
    if n < 1:
        raise ValueError("no packets sent")
    denominator = 1 + z ** 2 / n
    centre = (q + z ** 2 / (2 * n)) / denominator
    half = z * math.sqrt(q * (1 - q) / n + z ** 2 / (4 * n ** 2)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def udp_offered_bps(rate_bps: float) -> float:
    return UDP_OFFER_FACTOR * rate_bps


def udp_floor_bps(rate_bps: float, one_way: float) -> float:
    return UDP_FLOOR_FACTOR * rate_bps * (1 - one_way)


@dataclass
class Row:
    profile: str
    metric: str
    target: float | None
    measured: float | None
    lower: float | None
    upper: float | None
    result: str


def judge(profile: str, metric: str, target: float, measured: float | None, lower: float, upper: float | None) -> Row:
    inside = measured is not None and lower <= measured and (upper is None or measured <= upper)
    return Row(profile, metric, target, measured, lower, upper, "PASS" if inside else "FAIL")


def info(profile: str, metric: str, target: float | None, measured: float | None) -> Row:
    return Row(profile, metric, target, measured, None, None, "info" if measured is not None else "error")


def read_ping(text: str, profile: str) -> dict | None:
    try:
        return parse_ping(text)
    except ValueError as exc:
        print(f"error: {profile}: {exc}", file=sys.stderr)
        return None


def read_udp_rx_bps(text: str | None, profile: str) -> float | None:
    if text is None:
        print(f"error: {profile}: iperf3 did not run", file=sys.stderr)
        return None
    try:
        return parse_iperf_udp(text)["rx_bps"]
    except ValueError as exc:
        print(f"error: {profile}: {exc}", file=sys.stderr)
        return None


def evaluate(p: Profile, raw: dict) -> list[Row]:
    one_way = p.loss_pct / 100.0
    rows: list[Row] = []
    if raw.get("baseline") is not None:
        baseline = read_ping(raw["baseline"], p.name)
        rows.append(info(p.name, "baseline_rtt_ms", None, baseline["avg"] if baseline else None))

    ping = read_ping(raw.get("ping") or "", p.name)
    target, lower, upper = rtt_bounds(p.delay_ms)
    q = round_trip_loss(one_way)
    jitter_target = mdev_target(p.jitter_ms, p.distribution)
    if ping is None:
        rows.append(Row(p.name, "rtt_avg_ms", target, None, lower, upper, "error"))
        rows.append(Row(p.name, "rtt_mdev_ms", jitter_target, None, None, None, "error"))
        rows.append(Row(p.name, "rt_loss_pct", 100.0 * q, None, None, None, "error"))
    else:
        rows.append(judge(p.name, "rtt_avg_ms", target, ping["avg"], lower, upper))
        rows.append(info(p.name, "rtt_mdev_ms", jitter_target, ping["mdev"]))
        low, high = wilson_interval(q, ping["sent"])
        rows.append(judge(p.name, "rt_loss_pct", 100.0 * q, ping["loss_pct"], 100.0 * low, 100.0 * high))

    rx_bps = read_udp_rx_bps(raw.get("udp"), p.name)
    rx_kbit = None if rx_bps is None else rx_bps / 1000.0
    if p.rate_bps is None:
        rows.append(info(p.name, "udp_rx_kbit", None, rx_kbit))
    else:
        floor = udp_floor_bps(p.rate_bps, one_way) / 1000.0
        expected = p.rate_bps * (1 - one_way) / 1000.0
        if rx_kbit is None:
            rows.append(Row(p.name, "udp_rx_kbit", expected, None, floor, None, "error"))
        else:
            rows.append(judge(p.name, "udp_rx_kbit", expected, rx_kbit, floor, None))
    return rows


def switch_argv(a: argparse.Namespace, profile: str) -> list[str]:
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", a.router_ssh, "sudo", "-n", a.router_cmd, profile]


def plan_profile(profile: str, p: Profile, a: argparse.Namespace) -> list[list[str]]:
    steps: list[list[str]] = []
    if a.router_ssh:
        steps.append(["switch", "-", *switch_argv(a, "clear")])
        steps.append(["settle", "-", "sleep", f"{a.settle:g}"])
        steps.append(["baseline", f"baseline_{profile}.txt", "ping", "-n", "-q", "-c", str(BASELINE_PING_COUNT), "-i", f"{a.interval:g}",
                      "-W", "2", a.target])
        steps.append(["switch", "-", *switch_argv(a, profile)])
        steps.append(["settle", "-", "sleep", f"{a.settle:g}"])
    steps.append(["ping", f"ping_{profile}.txt", "ping", "-n", "-q", "-c", str(a.count), "-i", f"{a.interval:g}",
                  "-W", "2", a.target])
    offered = udp_offered_bps(p.rate_bps) if p.rate_bps else a.no_limit_udp_bps
    steps.append(["udp", f"udp_{profile}.json", "iperf3", "-c", a.target, "-p", str(a.iperf_port), "-t", str(a.udp_time), "-J",
                  "-u", "-l", str(UDP_LEN), "-b", str(int(offered))])
    return steps


def read_raw(out_dir: Path, profile: str) -> dict:
    raw = {}
    for kind, name in (("baseline", f"baseline_{profile}.txt"), ("ping", f"ping_{profile}.txt"), ("udp", f"udp_{profile}.json")):
        f = out_dir / name
        raw[kind] = f.read_text(encoding="utf-8") if f.is_file() else None
    return raw


def _fmt(v: float | None) -> str:
    return "" if v is None else f"{v:.3f}"


def print_table(rows: list[Row]) -> None:
    for r in rows:
        print(f"{r.profile:8} {r.metric:12} target={_fmt(r.target):>10} measured={_fmt(r.measured):>10} "
              f"lower={_fmt(r.lower):>10} upper={_fmt(r.upper):>10} {r.result}")


def write_csv(rows: list[Row], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CSV_FIELDS)
        for r in rows:
            w.writerow([r.profile, r.metric, _fmt(r.target), _fmt(r.measured), _fmt(r.lower), _fmt(r.upper), r.result])


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="validate-profiles.sh")
    ap.add_argument("command", choices=["plan", "evaluate"])
    ap.add_argument("--target", default="10.10.3.1")
    ap.add_argument("--router-ssh", metavar="USER@HOST")
    ap.add_argument("--router-cmd", default="/opt/agri-router/wan-profile.sh")
    ap.add_argument("--current", metavar="NAME")
    ap.add_argument("--profiles", default="")
    ap.add_argument("--count", type=int, default=PING_COUNT)
    ap.add_argument("--interval", type=float, default=0.2)
    ap.add_argument("--udp-time", type=int, default=UDP_MIN_SECONDS)
    ap.add_argument("--no-limit-udp-bps", type=int, default=NO_LIMIT_UDP_BPS)
    ap.add_argument("--iperf-port", type=int, default=5201)
    ap.add_argument("--settle", type=float, default=3.0)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--profiles-conf", type=Path, default=ROUTER_DIR / "profiles.conf")
    return ap


def selected_profiles(ap, a, profiles: dict[str, Profile], aliases: dict[str, str]) -> list[str]:
    def canonical(name: str) -> str:
        name = aliases.get(name.strip(), name.strip())
        if name not in profiles:
            ap.error(f"unknown profile {name!r}")
        return name

    if a.current:
        if a.router_ssh:
            ap.error("--current and --router-ssh are mutually exclusive")
        return [canonical(a.current)]
    if not a.router_ssh:
        ap.error("pass --router-ssh USER@HOST, or apply one profile on the router and pass --current NAME")
    if a.profiles:
        return list(dict.fromkeys(canonical(n) for n in a.profiles.split(",") if n.strip()))
    return list(profiles)


def validate_args(ap, a) -> None:
    if not 1 <= a.count <= 100_000 or not 0.002 <= a.interval <= 10 or not UDP_MIN_SECONDS <= a.udp_time <= 3600:
        ap.error("--count, --interval or --udp-time out of range")
    if a.no_limit_udp_bps < 1:
        ap.error("--no-limit-udp-bps out of range")
    if not 1 <= a.iperf_port <= 65535:
        ap.error("--iperf-port out of range")
    if not 0 <= a.settle <= 600:
        ap.error("--settle out of range")
    if not RE_HOST.match(a.target):
        ap.error(f"invalid --target {a.target!r}")
    if a.router_ssh and not RE_SSH_DEST.match(a.router_ssh):
        ap.error(f"invalid --router-ssh {a.router_ssh!r}")
    if not RE_REMOTE_CMD.match(a.router_cmd):
        ap.error(f"invalid --router-cmd {a.router_cmd!r}")


def run_plan(a, names: list[str], profiles: dict[str, Profile], run_utc: str) -> int:
    out_dir = a.out or Path(f"validation-{run_utc}")
    print(f"out\t{out_dir.as_posix()}")
    steps: list[list[str]] = []
    for name in names:
        steps += plan_profile(name, profiles[name], a)
    for step in steps:
        print("step\t" + "\t".join(step))
    if a.router_ssh:
        print("cleanup\t" + "\t".join(switch_argv(a, "clear")))
    return 0


def run_evaluate(a, ap, names: list[str], profiles: dict[str, Profile]) -> int:
    if a.out is None:
        ap.error("evaluate needs --out")
    rows: list[Row] = []
    for name in names:
        rows += evaluate(profiles[name], read_raw(a.out, name))
    print_table(rows)
    csv_path = a.out / CSV_NAME
    write_csv(rows, csv_path)
    failed = sum(r.result == "FAIL" for r in rows)
    errors = sum(r.result == "error" for r in rows)
    print(f"{failed} failed, {errors} errors of {len(rows)} rows; CSV: {csv_path.as_posix()}")
    return 1 if failed or errors else 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(newline="\n")
    ap = build_parser()
    a = ap.parse_args(argv)
    try:
        profiles, aliases = load_profiles(a.profiles_conf)
    except (OSError, ConfigError) as exc:
        ap.error(str(exc))
    validate_args(ap, a)
    names = selected_profiles(ap, a, profiles, aliases)
    run_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if a.command == "plan":
        return run_plan(a, names, profiles, run_utc)
    return run_evaluate(a, ap, names, profiles)


if __name__ == "__main__":
    sys.exit(main())
