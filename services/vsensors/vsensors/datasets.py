from __future__ import annotations

import bisect
import csv
import io
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


class DatasetError(ValueError):
    pass


@dataclass
class Series:
    t: list[float]
    soil: list[float]
    temp: list[float]
    hum: list[float]
    step: float

    def __post_init__(self) -> None:
        if len(self.t) < 2:
            raise DatasetError("need at least 2 valid rows")
        self.span = self.t[-1] - self.t[0] + self.step

    def at(self, t: float) -> tuple[float, float, float]:
        x = self.t[0] + math.fmod(t, self.span)
        if x < self.t[0]:
            x += self.span
        i = bisect.bisect_right(self.t, x) - 1
        j = i + 1
        if j >= len(self.t):
            t1, j = self.t[0] + self.span, 0
        else:
            t1 = self.t[j]
        w = (x - self.t[i]) / (t1 - self.t[i]) if t1 > self.t[i] else 0.0
        return (self.soil[i] + w * (self.soil[j] - self.soil[i]),
                self.temp[i] + w * (self.temp[j] - self.temp[i]),
                self.hum[i] + w * (self.hum[j] - self.hum[i]))


def _num(v: str | None) -> float | None:
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    try:
        x = float(v)
    except ValueError:
        return None
    if not math.isfinite(x) or x <= -99:
        return None
    return x


def _ts(v: str) -> float | None:
    v = v.strip()
    x = _num(v)
    if x is not None:
        return x / 1000.0 if x > 1e11 else x
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _build(rows: list[tuple[float, float, float, float]]) -> Series:
    rows.sort(key=lambda r: r[0])
    dedup: list[tuple[float, float, float, float]] = []
    for r in rows:
        if dedup and r[0] <= dedup[-1][0]:
            continue
        dedup.append(r)
    if len(dedup) < 2:
        raise DatasetError("need at least 2 valid rows")
    t0 = dedup[0][0]
    gaps = sorted(b[0] - a[0] for a, b in zip(dedup, dedup[1:]))
    step = gaps[(len(gaps) - 1) // 2]
    return Series(t=[r[0] - t0 for r in dedup], soil=[r[1] for r in dedup],
                  temp=[r[2] for r in dedup], hum=[r[3] for r in dedup], step=step)


def _clean_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def _find(header: list[str], *needles: str) -> int | None:
    for i, h in enumerate(header):
        hl = h.lower()
        if all(n in hl for n in needles):
            return i
    return None


def _bound(day: str | None, end_of_day: bool) -> float | None:
    if day is None:
        return None
    moment = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    return moment + 86400.0 if end_of_day else moment


def parse_scan(text: str, start: str | None = None, end: str | None = None) -> Series:
    first, last = _bound(start, False), _bound(end, True)
    lines = _clean_lines(text)
    if not lines:
        raise DatasetError("empty file")
    reader = csv.reader(io.StringIO("\n".join(lines)))
    header = next(reader)
    i_date = _find(header, "date")
    i_soil = _find(header, "soil moisture")
    i_temp = _find(header, "air temperature")
    if i_temp is None:
        i_temp = _find(header, "temperature")
    i_hum = _find(header, "humidity")
    if None in (i_date, i_soil, i_temp, i_hum):
        raise DatasetError(f"SCAN columns not found in header: {header}")
    fahrenheit = "degf" in header[i_temp].lower()
    rows = []
    for rec in reader:
        if len(rec) <= max(i_date, i_soil, i_temp, i_hum):
            continue
        t, soil, temp, hum = _ts(rec[i_date]), _num(rec[i_soil]), _num(rec[i_temp]), _num(rec[i_hum])
        if None in (t, soil, temp, hum):
            continue
        if (first is not None and t < first) or (last is not None and t >= last):
            continue
        if fahrenheit:
            temp = (temp - 32.0) * 5.0 / 9.0
        if not (0 <= soil <= 100 and 0 <= hum <= 100 and -50 <= temp <= 70):
            continue
        rows.append((t, soil, temp, hum))
    return _build(rows)


_ALIASES = {
    "ts": ("ts", "timestamp", "time", "epoch", "datetime"),
    "soil": ("soil_moisture", "soil", "moisture", "soil_pct"),
    "temp": ("temp_c", "temperature", "temp", "t"),
    "hum": ("humidity", "hum", "rh", "air_humidity"),
    "device": ("device_id", "device", "id"),
}


def parse_esp32(text: str, device_id: str = "") -> Series:
    lines = _clean_lines(text)
    if not lines:
        raise DatasetError("empty file")
    reader = csv.reader(io.StringIO("\n".join(lines)))
    header = [h.strip().lower() for h in next(reader)]
    idx: dict[str, int | None] = {}
    for key, names in _ALIASES.items():
        idx[key] = next((header.index(n) for n in names if n in header), None)
    if None in (idx["soil"], idx["temp"], idx["hum"]):
        raise DatasetError(f"ESP32 CSV needs soil_moisture, temp_c, humidity columns, got {header}")
    rows = []
    for n, rec in enumerate(reader):
        if device_id and idx["device"] is not None and rec[idx["device"]].strip() != device_id:
            continue
        try:
            soil, temp, hum = (_num(rec[idx[k]]) for k in ("soil", "temp", "hum"))
            t = _ts(rec[idx["ts"]]) if idx["ts"] is not None else float(n)
        except IndexError:
            continue
        if None in (t, soil, temp, hum):
            continue
        rows.append((t, soil, temp, hum))
    return _build(rows)


def load_scan(path: str | Path, start: str | None = None, end: str | None = None) -> Series:
    return parse_scan(_read(path), start, end)


def load_esp32(path: str | Path, device_id: str = "") -> Series:
    return parse_esp32(_read(path), device_id)


def _read(path: str | Path) -> str:
    p = Path(path)
    if not p.is_file():
        raise DatasetError(f"file not found: {p}")
    return p.read_text(encoding="utf-8-sig", errors="replace")
