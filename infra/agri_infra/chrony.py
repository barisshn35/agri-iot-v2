from __future__ import annotations

import argparse
import csv
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass

_HUMAN_KEYS = {
    "Reference ID": "ref",
    "Stratum": "stratum",
    "System time": "system_s",
    "Last offset": "last_s",
    "RMS offset": "rms_s",
    "Frequency": "freq_ppm",
    "Root delay": "root_delay_s",
    "Root dispersion": "root_dispersion_s",
    "Leap status": "leap",
}


@dataclass
class Tracking:
    ref: str
    stratum: int
    system_s: float
    last_s: float
    rms_s: float
    freq_ppm: float
    root_delay_s: float
    root_dispersion_s: float
    leap: str

    @property
    def max_error_ms(self) -> float:
        return (abs(self.system_s) + self.root_dispersion_s + self.root_delay_s / 2) * 1000


@dataclass
class Summary:
    host: str
    ts: float
    ref: str
    stratum: int
    offset_ms: float
    last_offset_ms: float
    rms_offset_ms: float
    freq_ppm: float
    root_delay_ms: float
    root_dispersion_ms: float
    max_error_ms: float
    leap: str
    threshold_ms: float
    status: str
    reason: str


def _num(tok: str) -> float:
    return float(tok.split()[0])


def parse(text: str) -> Tracking:
    text = text.strip()
    if not text:
        raise ValueError("empty chronyc output")
    first = text.splitlines()[0]
    if ":" not in first.split(",")[0] and first.count(",") >= 13:
        f = next(csv.reader([first]))
        return Tracking(ref=f"{f[0]} ({f[1]})", stratum=int(f[2]), system_s=float(f[4]),
                        last_s=float(f[5]), rms_s=float(f[6]), freq_ppm=float(f[7]),
                        root_delay_s=float(f[10]), root_dispersion_s=float(f[11]),
                        leap=f[13].strip())
    vals: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = _HUMAN_KEYS.get(k.strip())
        if key:
            vals[key] = v.strip()
    missing = [k for k in ("stratum", "system_s", "leap") if k not in vals]
    if missing:
        raise ValueError(f"unrecognised chronyc output (missing {missing})")
    sys_s = _num(vals["system_s"])
    if "slow" in vals["system_s"]:
        sys_s = -sys_s
    freq = _num(vals.get("freq_ppm", "0"))
    if "slow" in vals.get("freq_ppm", ""):
        freq = -freq
    return Tracking(ref=vals.get("ref", "?"), stratum=int(_num(vals["stratum"])), system_s=sys_s,
                    last_s=_num(vals.get("last_s", "0")), rms_s=_num(vals.get("rms_s", "0")),
                    freq_ppm=freq, root_delay_s=_num(vals.get("root_delay_s", "0")),
                    root_dispersion_s=_num(vals.get("root_dispersion_s", "0")), leap=vals["leap"])


def summarize(t: Tracking, threshold_ms: float = 1.0, host: str | None = None) -> Summary:
    off = abs(t.system_s) * 1000
    last = abs(t.last_s) * 1000
    reasons = []
    if t.stratum <= 0 or t.stratum >= 16 or t.leap.lower().startswith("not synch"):
        reasons.append("not synchronised")
    elif t.leap != "Normal":
        reasons.append(f"leap status {t.leap}")
    if off >= threshold_ms:
        reasons.append(f"offset {off:.3f} ms >= {threshold_ms} ms")
    if last >= threshold_ms:
        reasons.append(f"last offset {last:.3f} ms >= {threshold_ms} ms")
    return Summary(host=host or socket.gethostname(), ts=round(time.time(), 3), ref=t.ref,
                   stratum=t.stratum, offset_ms=round(off, 4), last_offset_ms=round(last, 4),
                   rms_offset_ms=round(t.rms_s * 1000, 4), freq_ppm=round(t.freq_ppm, 3),
                   root_delay_ms=round(t.root_delay_s * 1000, 4),
                   root_dispersion_ms=round(t.root_dispersion_s * 1000, 4),
                   max_error_ms=round(t.max_error_ms, 4), leap=t.leap, threshold_ms=threshold_ms,
                   status="FAIL" if reasons else "PASS", reason="; ".join(reasons) or "ok")


def format_text(s: Summary) -> str:
    return (f"{s.host}: {s.status}  offset {s.offset_ms:.3f} ms (last {s.last_offset_ms:.3f}, "
            f"rms {s.rms_offset_ms:.3f}), max error {s.max_error_ms:.3f} ms, stratum {s.stratum}, "
            f"ref {s.ref}, leap {s.leap}  [{s.reason}]")


def append_csv(path: str, s: Summary) -> None:
    row = asdict(s)
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def read_tracking() -> str:
    return subprocess.run(["chronyc", "-c", "tracking"], check=True, capture_output=True,
                          text=True, timeout=10).stdout


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="skew", description="chronyc tracking offset against a threshold")
    p.add_argument("--threshold-ms", type=float, default=1.0)
    p.add_argument("--stdin", action="store_true", help="read chronyc output from stdin")
    p.add_argument("--csv", help="append the summary to this CSV file")
    p.add_argument("--json", action="store_true")
    p.add_argument("--host")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)
    if a.dry_run:
        print("would run: chronyc -c tracking")
        return 0
    try:
        s = summarize(parse(sys.stdin.read() if a.stdin else read_tracking()), a.threshold_ms, a.host)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    print(json.dumps(asdict(s)) if a.json else format_text(s))
    if a.csv:
        append_csv(a.csv, s)
    return 0 if s.status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
