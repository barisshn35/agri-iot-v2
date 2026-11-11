from __future__ import annotations

import argparse
import csv
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from typing import Callable

from . import chrony
from .inventory import Host, Inventory, InventoryError, load, load_raw

PASS, FAIL, SKIP, DRY = "PASS", "FAIL", "SKIP", "DRY"
LABELS_DIR = "/var/lib/agri-iot/vsensors"
TEXTFILE_DIR = "/var/lib/node_exporter/textfile_collector"
DOCKER_ROLES = ("edge", "fog", "cloud")
CHRONY_LOG_DIR = "/var/log/chrony"
TRACKING_LOG = f"{CHRONY_LOG_DIR}/tracking.log"
TRACKING_READ_ROLES = ("edge", "fog", "cloud", "router")
CSV_DIR = "~/verify"

Runner = Callable[[list[str], float], tuple[int, str]]
Fetcher = Callable[[str, float], tuple[int, str]]


@dataclass
class Result:
    check: str
    target: str
    status: str
    value: str = ""
    detail: str = ""


@dataclass
class Check:
    name: str
    target: str
    cmd: list[str] | None
    evaluate: Callable[[int, str], Result]
    url: str | None = None
    timeout: float = 15


def run_cmd(cmd: list[str], timeout: float) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s"
    return p.returncode, p.stdout + (p.stderr if p.returncode else "")


def fetch(url: str, timeout: float) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, r.read(65536).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e)


def _ok(cond: bool) -> str:
    return PASS if cond else FAIL


def eval_hostname(expected: str):
    def ev(rc, out):
        got = out.strip().split(".")[0]
        return Result("hostname", expected, _ok(rc == 0 and got == expected), got)
    return ev


def eval_addr(net: str, ifname: str, expected: str):
    def ev(rc, out):
        if rc != 0:
            return Result(f"addr:{net}", ifname, FAIL, "", out.strip()[:120])
        try:
            data = json.loads(out or "[]")
        except ValueError:
            return Result(f"addr:{net}", ifname, FAIL, "", "unparsable ip -j output")
        addrs, state = [], "?"
        for link in data:
            state = link.get("operstate", "?")
            addrs += [f"{a['local']}/{a['prefixlen']}" for a in link.get("addr_info", [])
                      if a.get("family") == "inet"]
        ok = expected in addrs and state in ("UP", "UNKNOWN")
        return Result(f"addr:{net}", ifname, _ok(ok), ",".join(addrs) or "-",
                      f"expected {expected}, link {state}")
    return ev


def eval_routes(h: Host, inv: Inventory):
    mgmt_if = h.interfaces["mgmt"]
    gw = inv.mgmt.get("gateway")

    def ev(rc, out):
        if rc != 0:
            return [Result("routes", "", FAIL, "", out.strip()[:120])]
        try:
            routes = json.loads(out or "[]")
        except ValueError:
            return [Result("routes", "", FAIL, "", "unparsable ip -j output")]
        res = []
        for r in h.routes:
            dev = h.interfaces[r.net]
            hit = [x for x in routes if x.get("dst") == r.to and x.get("gateway") == r.via
                   and x.get("dev") == dev]
            res.append(Result("route", f"{r.to} via {r.via}", _ok(bool(hit)),
                              dev if hit else "missing", f"dev {dev}"))
        defaults = [x for x in routes if x.get("dst") == "default"]
        bad = [x for x in defaults if x.get("dev") != mgmt_if]
        res.append(Result("no-default-on-experiment-nets", ",".join(
            v for k, v in h.interfaces.items() if k != "mgmt") or "-", _ok(not bad),
            ",".join(f"{x.get('dev')}" for x in bad) or "none",
            "default routes must only use the mgmt NIC"))
        mg = [x for x in defaults if x.get("dev") == mgmt_if]
        ok = any(x.get("gateway") == gw for x in mg)
        res.append(Result("default-route-mgmt", mgmt_if, _ok(ok),
                          ",".join(str(x.get("gateway")) for x in mg) or "missing",
                          f"expected via {gw}"))
        return res
    return ev


def eval_chrony(threshold_ms: float, host: str):
    def ev(rc, out):
        if rc != 0:
            return Result("chrony-offset", "", FAIL, "", out.strip()[:120])
        try:
            s = chrony.summarize(chrony.parse(out), threshold_ms, host)
        except ValueError as e:
            return Result("chrony-offset", "", FAIL, "", str(e))
        return Result("chrony-offset", s.ref, s.status, f"{s.offset_ms:.3f} ms",
                      f"max error {s.max_error_ms:.3f} ms; {s.reason}")
    return ev


def eval_node_exporter(target: str):
    def ev(code, body):
        ok = code == 200 and "node_exporter_build_info" in body
        return Result("node_exporter", target, _ok(ok), f"HTTP {code}" if code else "down",
                      "" if ok else body.strip()[:120])
    return ev


_LOSS = re.compile(r"([\d.]+)% packet loss")
_RTT = re.compile(r"= [\d.]+/([\d.]+)/[\d.]+/([\d.]+) ms")


def parse_ping(out: str) -> tuple[float | None, float | None, float | None]:
    loss = _LOSS.search(out)
    rtt = _RTT.search(out)
    return (float(loss.group(1)) if loss else None,
            float(rtt.group(1)) if rtt else None, float(rtt.group(2)) if rtt else None)


def eval_ping(label: str, ip: str, expect_reach: bool, max_loss: float):
    def ev(rc, out):
        loss, avg, mdev = parse_ping(out)
        if loss is None:
            return Result(label, ip, FAIL if expect_reach else PASS, "no reply",
                          out.strip().splitlines()[-1][:120] if out.strip() else "")
        if expect_reach:
            ok = loss <= max_loss and avg is not None
            val = f"{avg:.2f} ms" if avg is not None else "-"
            return Result(label, ip, _ok(ok), val, f"loss {loss:g}%, mdev {mdev} ms")
        return Result(label, ip, _ok(loss == 100), f"loss {loss:g}%",
                      "must be unreachable (Fog does not forward; cloud only via broker)")
    return ev


def parse_iperf(out: str) -> float:
    data = json.loads(out)
    if "error" in data:
        raise ValueError(data["error"])
    end = data["end"]
    s = end.get("sum_received") or end.get("sum")
    return float(s["bits_per_second"]) / 1e6


def eval_ip_forward(rc, out):
    value = out.strip()
    return Result("ip-forward", "router", _ok(rc == 0 and value == "1"), value or "-", "the router must forward between wan-a and wan-b")


def eval_labels_dir(rc, out):
    value = out.strip()
    return Result("labels-dir", LABELS_DIR, _ok(rc == 0 and value == "10001"), value or "missing", "owner must be uid 10001")


def eval_docker_driver(rc, out):
    value = out.strip()
    if rc != 0:
        return Result("docker-driver", "docker info", FAIL, "", value[:120])
    return Result("docker-driver", "docker info", _ok(value == "overlay2"), value or "-",
                  "must be overlay2; cAdvisor v0.49.1 cannot read containers from the containerd image store")


def eval_textfile_dir(rc, out):
    value = out.strip()
    group = value.split(" ")[0].partition(":")[2]
    ok = rc == 0 and value.startswith("root:") and value.endswith(" 2775") and group not in ("", "root", "node_exporter")
    return Result("textfile-dir", TEXTFILE_DIR, _ok(ok), value or "missing",
                  "root:<writer group> 2775 so the orchestrator can write agri_orchestrator.prom; run textfile-writer.sh")


def eval_tracking_log(rc, out):
    modes = out.strip().splitlines()
    detail = f"the orchestrator user reads it over SSH: others need r-x on {CHRONY_LOG_DIR} and r on the file; run chrony/setup.sh"
    if rc != 0 or len(modes) != 2 or not all(re.fullmatch(r"[0-7]{3,4}", mode) for mode in modes):
        return Result("chrony-log-readable", TRACKING_LOG, FAIL, " ".join(modes)[:60] or "missing", detail)
    folder, log = (int(mode, 8) for mode in modes)
    ok = folder & 0o5 == 0o5 and log & 0o4 == 0o4
    return Result("chrony-log-readable", TRACKING_LOG, _ok(ok), " ".join(modes), detail)


def eval_iperf(label: str, ip: str, min_mbps: float):
    def ev(rc, out):
        try:
            mbps = parse_iperf(out)
        except json.JSONDecodeError:
            msg = out.strip()[:120] or f"exit {rc}"
            return Result(label, ip, FAIL, "", f"{msg} (is `iperf3 -s` running on {ip}?)")
        except (ValueError, KeyError, TypeError) as e:
            msg = str(e)
            return Result(label, ip, FAIL, "", f"{msg} (is `iperf3 -s` running on {ip}?)")
        return Result(label, ip, _ok(mbps >= min_mbps), f"{mbps:.1f} Mbit/s",
                      f"min {min_mbps} Mbit/s")
    return ev


def build_checks(inv: Inventory, h: Host, opt) -> list[Check]:
    checks = [Check("hostname", h.name, ["hostname"], eval_hostname(h.name))]
    for net, ifname in h.interfaces.items():
        exp = h.addresses[net]
        checks.append(Check(f"addr:{net}", ifname, ["ip", "-j", "addr", "show", "dev", ifname],
                            eval_addr(net, ifname, exp)))
    checks.append(Check("routes", "", ["ip", "-j", "route", "show"], eval_routes(h, inv)))
    checks.append(Check("chrony-offset", "", ["chronyc", "-c", "tracking"],
                        eval_chrony(opt.threshold_ms, h.name)))
    checks.append(Check("node_exporter", "127.0.0.1:9100", None,
                        eval_node_exporter("127.0.0.1:9100"),
                        url="http://127.0.0.1:9100/metrics", timeout=5))
    if h.role == "monitoring" and opt.all_targets:
        for o in sorted(inv.hosts.values(), key=lambda x: x.name):
            if o is h:
                continue
            t = f"{o.mgmt_ip}:9100"
            checks.append(Check("node_exporter", f"{o.name} {t}", None, eval_node_exporter(t),
                                url=f"http://{t}/metrics", timeout=5))

    def ping(label, ip, reach=True):
        n = str(opt.ping_count if reach else 2)
        checks.append(Check(label, ip, ["ping", "-n", "-q", "-c", n, "-i", "0.2", "-W", "1", ip],
                            eval_ping(label, ip, reach, opt.max_loss),
                            timeout=opt.ping_count * 0.2 + 5))

    fog = inv.by_role("fog")[0] if inv.by_role("fog") else None
    router = inv.by_role("router")[0] if inv.by_role("router") else None
    cloud = inv.by_role("cloud")[0] if inv.by_role("cloud") else None
    if h.role in DOCKER_ROLES:
        checks.append(Check("docker-driver", "docker info", ["docker", "info", "--format", "{{.Driver}}"], eval_docker_driver))
    if h.role == "monitoring":
        checks.append(Check("textfile-dir", TEXTFILE_DIR, ["stat", "-c", "%U:%G %a", TEXTFILE_DIR], eval_textfile_dir))
    if h.role in TRACKING_READ_ROLES:
        checks.append(Check("chrony-log-readable", TRACKING_LOG, ["stat", "-c", "%a", CHRONY_LOG_DIR, TRACKING_LOG], eval_tracking_log))
    if h.role == "edge":
        checks.append(Check("labels-dir", LABELS_DIR, ["stat", "-c", "%u", LABELS_DIR], eval_labels_dir))
    if h.role == "edge" and fog:
        ping("ping:edge->fog", fog.ip("field"))
        if cloud:
            ping("isolation:edge-/->cloud", cloud.ip("wan_b"), reach=False)
    if h.role == "fog":
        if router:
            ping("ping:fog->router", router.ip("wan_a"))
        if cloud:
            ping("ping:fog->cloud", cloud.ip("wan_b"))
    if h.role == "router":
        checks.append(Check("ip-forward", "router", ["sysctl", "-n", "net.ipv4.ip_forward"], eval_ip_forward))
        if fog:
            ping("ping:router->fog", fog.ip("wan_a"))
        if cloud:
            ping("ping:router->cloud", cloud.ip("wan_b"))
    if h.role == "cloud":
        if router:
            ping("ping:cloud->router", router.ip("wan_b"))
        if fog:
            ping("ping:cloud->fog", fog.ip("wan_a"))
            ping("isolation:cloud-/->field", fog.ip("field"), reach=False)
    ntp = inv.hosts.get(inv.raw.get("ntp_server", "monitoring"))
    if ntp and ntp is not h and ntp.mgmt_ip:
        ping("ping:mgmt->ntp", ntp.mgmt_ip)

    if not opt.no_iperf:
        t = str(opt.iperf_time)
        if h.role == "edge" and fog:
            checks.append(Check("iperf3:edge->fog", fog.ip("field"),
                                ["iperf3", "-c", fog.ip("field"), "-t", t, "-J"],
                                eval_iperf("iperf3:edge->fog", fog.ip("field"), opt.iperf_min_mbps),
                                timeout=opt.iperf_time + 15))
        if h.role == "fog" and cloud:
            checks.append(Check("iperf3:fog->cloud", cloud.ip("wan_b"),
                                ["iperf3", "-c", cloud.ip("wan_b"), "-t", t, "-J"],
                                eval_iperf("iperf3:fog->cloud", cloud.ip("wan_b"), opt.iperf_min_mbps),
                                timeout=opt.iperf_time + 15))
    return checks


def execute(checks: list[Check], dry_run: bool, runner: Runner = run_cmd,
            fetcher: Fetcher = fetch) -> list[Result]:
    results: list[Result] = []
    for c in checks:
        if dry_run:
            what = " ".join(c.cmd) if c.cmd else f"GET {c.url}"
            results.append(Result(c.name, c.target, DRY, "", what))
            continue
        rc, out = runner(c.cmd, c.timeout) if c.cmd else fetcher(c.url, c.timeout)
        r = c.evaluate(rc, out)
        results.extend(r if isinstance(r, list) else [r])
    return results


COLUMNS = ("check", "target", "status", "value", "detail")


def format_table(host: str, results: list[Result]) -> str:
    rows = [COLUMNS] + [tuple(str(getattr(r, k)) for k in COLUMNS) for r in results]
    widths = [min(max(len(r[i]) for r in rows), 60) for i in range(len(COLUMNS) - 1)]
    out = [f"verify: {host}"]
    for i, r in enumerate(rows):
        cells = [r[j][:60].ljust(widths[j]) for j in range(len(COLUMNS) - 1)] + [r[-1]]
        out.append("  ".join(c if i else c.upper() for c in cells).rstrip())
    n = {s: sum(1 for r in results if r.status == s) for s in (PASS, FAIL, SKIP, DRY)}
    out.append(" ".join(f"{k}={v}" for k, v in n.items() if v) or "no checks")
    return "\n".join(out)


def write_csv(path: str, host: str, results: list[Result], ts: float) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(("ts", "host") + COLUMNS)
        for r in results:
            w.writerow((f"{ts:.3f}", host) + tuple(getattr(r, k) for k in COLUMNS))


def resolve_host(inventory: str | None, name: str, edges: int | None) -> tuple[Inventory, Host]:
    inv = load(inventory, edges)
    if name in inv.hosts:
        return inv, inv.hosts[name]
    m = re.fullmatch(r"edge(\d+)", name)
    if m:
        count = int((load_raw(inventory).get("edges") or {}).get("count", 0))
        inv = load(inventory, max(count, edges or 0, int(m.group(1))))
        if name in inv.hosts:
            return inv, inv.hosts[name]
    raise InventoryError(f"host {name!r} is not in the inventory (use --host)")


def main(argv: list[str] | None = None, runner: Runner = run_cmd, fetcher: Fetcher = fetch) -> int:
    p = argparse.ArgumentParser(prog="verify", description="Verify this VM against the inventory")
    p.add_argument("--host", default=socket.gethostname().split(".")[0])
    p.add_argument("--inventory")
    p.add_argument("--edges", type=int)
    p.add_argument("--dry-run", action="store_true", help="list the checks, run nothing")
    p.add_argument("--csv", help="CSV path (default ~/verify/verify-<host>-<UTC time>.csv)")
    p.add_argument("--no-csv", action="store_true")
    p.add_argument("--no-iperf", action="store_true")
    p.add_argument("--iperf-time", type=int, default=5)
    p.add_argument("--iperf-min-mbps", type=float, default=1.0)
    p.add_argument("--ping-count", type=int, default=5)
    p.add_argument("--max-loss", type=float, default=0.0, help="allowed ping loss %%")
    p.add_argument("--threshold-ms", type=float, default=1.0, help="chrony offset limit")
    p.add_argument("--no-all-targets", dest="all_targets", action="store_false",
                   help="monitoring VM: only check the local node_exporter")
    a = p.parse_args(argv)
    try:
        inv, h = resolve_host(a.inventory, a.host, a.edges)
    except InventoryError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    ts = time.time()
    results = execute(build_checks(inv, h, a), a.dry_run, runner, fetcher)
    print(format_table(h.name, results))
    if not a.no_csv and not a.dry_run:
        path = a.csv
        if not path:
            folder = os.path.expanduser(CSV_DIR)
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"verify-{h.name}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(ts))}.csv")
        write_csv(path, h.name, results, ts)
        print(f"csv: {path}")
    return 1 if any(r.status == FAIL for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
