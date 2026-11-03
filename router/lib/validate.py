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

RTT_TOL_REL, RTT_TOL_ABS_MS = 0.10, 2.0
MDEV_TOL_REL, MDEV_TOL_ABS_MS = 0.35, 1.0
LOSS_SIGMAS, LOSS_TOL_MIN_PCT = 3.0, 0.5
RATE_TOL_REL = 0.10
PING_FRAME_BYTES = 98
UDP_LEN = 1400
UDP_OVERHEAD = 8 + 20 + 14
LOSS_TEST_FRACTION = 0.5
RATE_TEST_FACTOR = 1.25
NO_RATE_UDP_BPS = 10_000_000

TIME_UNITS = {"us": 1e-3, "ms": 1.0, "s": 1000.0}
RATE_UNITS = {"bit": 1, "kbit": 1e3, "mbit": 1e6, "gbit": 1e9}
RE_PROFILE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
RE_TIME = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(us|ms|s)$")
RE_LOSS = re.compile(r"^([0-9]{1,2}(?:\.[0-9]+)?|100)%$")
RE_RATE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(bit|kbit|mbit|gbit)$")
RE_SSH_DEST = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*@?[A-Za-z0-9_.:-]*$")
RE_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.:-]{0,251}[A-Za-z0-9])?$")
RE_REMOTE_CMD = re.compile(r"^/[A-Za-z0-9_./-]+$")
CSV_FIELDS = ["run_utc", "profile", "metric", "expected", "tolerance", "measured", "unit", "result", "note"]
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


def parse_iperf_tcp(text: str) -> dict:
    end = _iperf_doc(text)["end"]
    rcv = end.get("sum_received") or {}
    if rcv.get("bits_per_second") is None:
        raise ValueError("iperf3: no TCP receiver throughput")
    return {"rx_bps": float(rcv["bits_per_second"])}


@dataclass(frozen=True)
class Expected:
    rtt_ms: float
    mdev_ms: float
    ping_loss_pct: float
    udp_loss_pct: float
    udp_rate_bps: float | None


def expected_for(p: Profile, base_rtt_ms: float = 0.0, base_mdev_ms: float = 0.0) -> Expected:
    serialisation_ms = 2 * PING_FRAME_BYTES * 8 / p.rate_bps * 1000.0 if p.rate_bps else 0.0
    sigma = p.jitter_ms if p.distribution == "normal" else p.jitter_ms / math.sqrt(3)
    loss = p.loss_pct / 100.0
    return Expected(
        rtt_ms=base_rtt_ms + 2 * p.delay_ms + serialisation_ms,
        mdev_ms=math.sqrt(base_mdev_ms ** 2 + 2 * sigma ** 2),
        ping_loss_pct=100.0 * (1 - (1 - loss) ** 2),
        udp_loss_pct=100.0 * loss,
        udp_rate_bps=p.rate_bps * UDP_LEN / (UDP_LEN + UDP_OVERHEAD) if p.rate_bps else None,
    )


def loss_tolerance(expected_pct: float, n: int) -> float:
    e = expected_pct / 100.0
    sigma = math.sqrt(e * (1 - e) / n) * 100.0 if n > 0 else 100.0
    return max(LOSS_TOL_MIN_PCT, LOSS_SIGMAS * sigma)


@dataclass
class Row:
    profile: str
    metric: str
    expected: float | None
    tolerance: float | None
    measured: float | None
    unit: str
    result: str
    note: str = ""


def _judge(profile: str, metric: str, exp: float, tol: float, meas: float | None, unit: str) -> Row:
    if meas is None:
        return Row(profile, metric, exp, tol, None, unit, "FAIL", "not measured")
    return Row(profile, metric, exp, tol, meas, unit, "PASS" if abs(meas - exp) <= tol else "FAIL")


def evaluate(p: Profile, raw: dict, base_rtt_ms: float = 0.0, base_mdev_ms: float = 0.0) -> list[Row]:
    e = expected_for(p, base_rtt_ms, base_mdev_ms)
    rows: list[Row] = []
    name = p.name

    if raw.get("ping") is None:
        rows.append(Row(name, "ping", None, None, None, "", "FAIL", "not measured"))
    else:
        try:
            ping = parse_ping(raw["ping"])
            rows.append(_judge(name, "rtt_avg_ms", e.rtt_ms, max(RTT_TOL_ABS_MS, RTT_TOL_REL * e.rtt_ms),
                               ping["avg"], "ms"))
            rows.append(_judge(name, "rtt_mdev_ms", e.mdev_ms, max(MDEV_TOL_ABS_MS, MDEV_TOL_REL * e.mdev_ms),
                               ping["mdev"], "ms"))
            rows.append(_judge(name, "ping_loss_pct", e.ping_loss_pct,
                               loss_tolerance(e.ping_loss_pct, ping["sent"]), ping["loss_pct"], "%"))
        except ValueError as exc:
            rows.append(Row(name, "ping", None, None, None, "", "FAIL", str(exc)))

    if raw.get("udp_loss") is None:
        rows.append(Row(name, "udp_loss_pct", e.udp_loss_pct, None, None, "%", "FAIL", "not measured"))
    else:
        try:
            u = parse_iperf_udp(raw["udp_loss"])
            rows.append(_judge(name, "udp_loss_pct", e.udp_loss_pct,
                               loss_tolerance(e.udp_loss_pct, u["packets"]), u["lost_pct"], "%"))
        except ValueError as exc:
            rows.append(Row(name, "udp_loss_pct", e.udp_loss_pct, None, None, "%", "FAIL", str(exc)))

    if e.udp_rate_bps is not None:
        exp_k = e.udp_rate_bps / 1000.0
        if raw.get("udp_rate") is None:
            rows.append(Row(name, "udp_rate_kbit", exp_k, RATE_TOL_REL * exp_k, None, "kbit/s", "FAIL", "not measured"))
        else:
            try:
                u = parse_iperf_udp(raw["udp_rate"])
                rows.append(_judge(name, "udp_rate_kbit", exp_k, RATE_TOL_REL * exp_k, u["rx_bps"] / 1000.0, "kbit/s"))
            except ValueError as exc:
                rows.append(Row(name, "udp_rate_kbit", exp_k, None, None, "kbit/s", "FAIL", str(exc)))
    elif raw.get("tcp") is not None:
        try:
            t = parse_iperf_tcp(raw["tcp"])
            rows.append(Row(name, "tcp_rate_kbit", None, None, t["rx_bps"] / 1000.0, "kbit/s", "INFO",
                            "no rate limit in this profile"))
        except ValueError as exc:
            rows.append(Row(name, "tcp_rate_kbit", None, None, None, "kbit/s", "FAIL", str(exc)))
    return rows


def switch_argv(a: argparse.Namespace, profile: str) -> list[str]:
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", a.router_ssh, "sudo", "-n", a.router_cmd, profile]


def plan_profile(profile: str, p: Profile | None, a: argparse.Namespace) -> list[list[str]]:
    steps: list[list[str]] = []
    if a.router_ssh:
        steps.append(["switch", "-", *switch_argv(a, profile)])
        steps.append(["settle", "-", "sleep", f"{a.settle:g}"])
    steps.append(["ping", f"ping_{profile}.txt", "ping", "-n", "-q", "-c", str(a.count), "-i", f"{a.interval:g}",
                  "-W", "2", a.target])
    if p is None:
        return steps
    iperf = ["iperf3", "-c", a.target, "-p", str(a.iperf_port), "-t", str(a.udp_time), "-J"]
    loss_bps = int(p.rate_bps * LOSS_TEST_FRACTION) if p.rate_bps else NO_RATE_UDP_BPS
    steps.append(["udp_loss", f"udp_loss_{profile}.json", *iperf, "-u", "-l", str(UDP_LEN), "-b", str(loss_bps)])
    if p.rate_bps:
        rate_bps = int(p.rate_bps * RATE_TEST_FACTOR)
        steps.append(["udp_rate", f"udp_rate_{profile}.json", *iperf, "-u", "-l", str(UDP_LEN), "-b", str(rate_bps)])
    else:
        steps.append(["tcp", f"tcp_{profile}.json", *iperf])
    return steps


def read_raw(out_dir: Path, profile: str) -> dict:
    raw = {}
    for kind, name in (("ping", f"ping_{profile}.txt"), ("udp_loss", f"udp_loss_{profile}.json"),
                       ("udp_rate", f"udp_rate_{profile}.json"), ("tcp", f"tcp_{profile}.json")):
        f = out_dir / name
        raw[kind] = f.read_text(encoding="utf-8") if f.is_file() else None
    return raw


def _fmt(v: float | None) -> str:
    return "" if v is None else f"{v:.3f}"


def print_table(rows: list[Row]) -> None:
    for r in rows:
        print(f"{r.profile:8} {r.metric:15} expected={_fmt(r.expected):>10} tol={_fmt(r.tolerance):>9} "
              f"measured={_fmt(r.measured):>10} {r.unit:7} {r.result} {r.note}".rstrip())


def write_csv(rows: list[Row], path: Path, run_utc: str) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(CSV_FIELDS)
        for r in rows:
            w.writerow([run_utc, r.profile, r.metric, _fmt(r.expected), _fmt(r.tolerance), _fmt(r.measured),
                        r.unit, r.result, r.note])


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="validate-profiles.sh")
    ap.add_argument("command", choices=["plan", "evaluate"])
    ap.add_argument("--target", default="10.10.3.1")
    ap.add_argument("--router-ssh", metavar="USER@HOST")
    ap.add_argument("--router-cmd", default="/opt/agri-router/wan-profile.sh")
    ap.add_argument("--current", metavar="NAME")
    ap.add_argument("--profiles", default="")
    ap.add_argument("--count", type=int, default=200)
    ap.add_argument("--interval", type=float, default=0.2)
    ap.add_argument("--udp-time", type=int, default=15)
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
    if not 1 <= a.count <= 100_000 or not 0.002 <= a.interval <= 10 or not 1 <= a.udp_time <= 3600:
        ap.error("--count, --interval or --udp-time out of range")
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
    steps = plan_profile("clear", None, a) if a.router_ssh else []
    for name in names:
        steps += plan_profile(name, profiles[name], a)
    for step in steps:
        print("step\t" + "\t".join(step))
    if a.router_ssh:
        print("cleanup\t" + "\t".join(switch_argv(a, "clear")))
    return 0


def run_evaluate(a, ap, names: list[str], profiles: dict[str, Profile], run_utc: str) -> int:
    if a.out is None:
        ap.error("evaluate needs --out")
    rows: list[Row] = []
    base_rtt, base_mdev = 0.0, 0.0
    base_file = a.out / "ping_clear.txt"
    if base_file.is_file():
        try:
            base = parse_ping(base_file.read_text(encoding="utf-8"))
            if base["avg"] is not None:
                base_rtt, base_mdev = base["avg"], base["mdev"] or 0.0
                rows.append(Row("clear", "rtt_avg_ms", None, None, base["avg"], "ms", "INFO", "baseline"))
                rows.append(Row("clear", "rtt_mdev_ms", None, None, base["mdev"], "ms", "INFO", "baseline"))
        except ValueError as exc:
            print(f"warning: baseline unreadable: {exc}", file=sys.stderr)
    for name in names:
        rows += evaluate(profiles[name], read_raw(a.out, name), base_rtt, base_mdev)
    print_table(rows)
    csv_path = a.out / CSV_NAME
    write_csv(rows, csv_path, run_utc)
    failed = sum(r.result == "FAIL" for r in rows)
    print(f"{failed} failed of {len(rows)} rows; CSV: {csv_path.as_posix()}")
    return 1 if failed else 0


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
    return run_evaluate(a, ap, names, profiles, run_utc)


if __name__ == "__main__":
    sys.exit(main())
