from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median
from typing import Hashable, Iterable, Sequence

RANGES: dict[str, int] = {
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "3h": 3 * 3600,
    "6h": 6 * 3600,
    "12h": 12 * 3600,
    "24h": 24 * 3600,
    "2d": 2 * 86400,
    "7d": 7 * 86400,
}
REFRESH: dict[str, int] = {
    "off": 0, "5s": 5, "10s": 10, "30s": 30, "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
}
DEFAULT_RANGE = "1h"
DEFAULT_REFRESH = "10s"

NICE_STEPS: tuple[int, ...] = (
    1, 2, 5, 10, 15, 30,
    60, 120, 300, 600, 900, 1800,
    3600, 7200, 10800, 21600, 43200,
    86400,
)
MIN_POINTS, MAX_POINTS = 50, 2000


def nice_step(raw_seconds: float) -> int:
    best = NICE_STEPS[0]
    for s in NICE_STEPS:
        if abs(s - raw_seconds) <= abs(best - raw_seconds):
            best = s
    return best


@dataclass(frozen=True)
class Window:
    start: int
    end: int
    step: int
    rate_window: int
    range_s: int


def compute_window(range_s: int, max_points: int, scrape_s: int, now: float) -> Window:
    points = max(MIN_POINTS, min(MAX_POINTS, int(max_points)))
    step = max(nice_step(range_s / points), scrape_s)
    end = int(math.floor(now / step) * step)
    start = int(math.floor((end - range_s) / step) * step)
    return Window(start=start, end=end, step=step, rate_window=rate_interval(step, scrape_s), range_s=range_s)


def rate_interval(step: int, scrape_s: int) -> int:
    return max(step + scrape_s, 4 * scrape_s)


def gap_threshold(timestamps: Sequence[float], step: int, floor_s: float = 0) -> float:
    diffs = [b - a for a, b in zip(timestamps, timestamps[1:]) if b > a]
    typical = median(diffs) if diffs else 0
    return max(3 * typical, 2 * step, floor_s)


def mark_gaps(points: Sequence[tuple[float, float]], step: int, floor_s: float = 0) -> list[list]:
    out: list[list] = []
    if not points:
        return out
    thr = gap_threshold([p[0] for p in points], step, floor_s)
    prev_t = None
    for t, v in points:
        if prev_t is not None and t - prev_t > thr:
            out.append([prev_t + step, None])
        out.append([t, v])
        prev_t = t
    return out


def percentile(sorted_values: Sequence[float], q: float) -> float | None:
    n = len(sorted_values)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_values[0])
    pos = (n - 1) * q / 100.0
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac)


def summarize(values: Iterable[float]) -> dict[str, float | int | None]:
    vals = sorted(values)
    n = len(vals)
    return {
        "n": n,
        "mean": (sum(vals) / n) if n else None,
        "p50": percentile(vals, 50),
        "p95": percentile(vals, 95),
        "p99": percentile(vals, 99),
        "min": vals[0] if n else None,
        "max": vals[-1] if n else None,
    }


def integrate_energy(samples: Sequence[tuple[float, float, Hashable]], max_gap_s: float,
                     start: float | None = None, end: float | None = None) -> dict[Hashable, dict[str, float]]:
    out: dict[Hashable, dict[str, float]] = {}
    for (t0, p0, group), (t1, p1, _next) in zip(samples, samples[1:]):
        if t1 <= t0 or t1 - t0 > max_gap_s:
            continue
        a, b = t0, t1
        if start is not None and b <= start or end is not None and a >= end:
            continue
        def p_at(t: float) -> float:
            return p0 + (p1 - p0) * (t - t0) / (t1 - t0)
        if start is not None and a < start:
            a = start
        if end is not None and b > end:
            b = end
        dt = b - a
        if dt <= 0:
            continue
        mwh = (p_at(a) + p_at(b)) / 2.0 * dt / 3600.0
        acc = out.setdefault(group, {"energy_mwh": 0.0, "seconds": 0.0})
        acc["energy_mwh"] += mwh
        acc["seconds"] += dt
    for acc in out.values():
        acc["avg_mw"] = acc["energy_mwh"] * 3600.0 / acc["seconds"] if acc["seconds"] else 0.0
    return out


def intervals_from_transitions(events: Sequence[tuple[float, str]], on_value: str, off_value: str,
                               range_end: float) -> list[list[float | None]]:
    out: list[list[float | None]] = []
    cur: float | None = None
    for ts, state in events:
        if state == on_value and cur is None:
            cur = ts
        elif state == off_value and cur is not None:
            out.append([cur, ts])
            cur = None
    if cur is not None:
        out.append([cur, None])
    return out
