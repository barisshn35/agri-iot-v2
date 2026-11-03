from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

ARCH_LABELS = {"edge": ("Edge", "Uç"), "fog": ("Fog", "Sis"), "cloud": ("Cloud", "Bulut")}
PROFILE_LABELS = {"good": ("good", "iyi"), "rural": ("rural", "kırsal"), "poor": ("poor", "zayıf")}
SIGNIFICANT_DIGITS = 8


def text(en: str, tr: str) -> dict[str, str]:
    return {"en": en, "tr": tr}


def arch_label(arch: str, suffix: str = "") -> dict[str, str]:
    en, tr = ARCH_LABELS[arch]
    return text(en + suffix, tr + suffix)


def sf_label(enabled: bool) -> dict[str, str]:
    return text("S&F on", "S&F açık") if enabled else text("S&F off", "S&F kapalı")


def clean_number(value: Any) -> int | float | None:
    if value is None or isinstance(value, (bool, np.bool_)):
        return None
    if isinstance(value, (int, np.integer)):
        return int(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if number == int(number) and abs(number) < 1e15:
        return int(number)
    return float(f"{number:.{SIGNIFICANT_DIGITS}g}")


def clean_cell(value: Any) -> str | int | float | bool | None:
    if isinstance(value, (bool, np.bool_)):
        return bool(value)
    if isinstance(value, str):
        return value
    return clean_number(value)


def axis(en: str, tr: str, unit: str = "", scale: str = "linear") -> dict[str, Any]:
    result: dict[str, Any] = {"label": text(en, tr), "scale": scale}
    if unit:
        result["unit"] = unit
    return result


def point(x: Any, y: Any, low: Any = None, high: Any = None) -> dict[str, Any]:
    result = {"x": x if isinstance(x, str) else clean_number(x), "y": clean_number(y)}
    if clean_number(low) is not None:
        result["low"] = clean_number(low)
    if clean_number(high) is not None:
        result["high"] = clean_number(high)
    return result


def series(identifier: str, label: dict[str, str], points: Iterable[dict[str, Any]]) -> dict[str, Any]:
    return {"id": identifier, "label": label, "points": list(points)}


def plot_chart(identifier: str, kind: str, title: dict[str, str], source_csv: str, x_axis: dict[str, Any],
               y_axis: dict[str, Any], chart_series: list[dict[str, Any]], *, note: dict[str, str] | None = None,
               markers: list[dict[str, Any]] | None = None, estimated: bool = False) -> dict[str, Any]:
    chart: dict[str, Any] = {"id": identifier, "kind": kind, "title": title, "source_csv": source_csv, "x_axis": x_axis,
                             "y_axis": y_axis, "series": chart_series}
    if note:
        chart["note"] = note
    if markers:
        chart["markers"] = markers
    if estimated:
        chart["estimated"] = True
    return chart


def table_chart(identifier: str, title: dict[str, str], source_csv: str, frame: pd.DataFrame,
                columns: Sequence[tuple[str, str, str]], *, note: dict[str, str] | None = None) -> dict[str, Any]:
    chart: dict[str, Any] = {
        "id": identifier,
        "kind": "table",
        "title": title,
        "source_csv": source_csv,
        "columns": [{"key": key, "label": text(en, tr)} for key, en, tr in columns],
        "rows": [{key: clean_cell(row[key]) for key, _, _ in columns} for _, row in frame.iterrows()],
    }
    if note:
        chart["note"] = note
    return chart


def summary(rq: str, charts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"format": 1, "rq": rq, "charts": charts}
