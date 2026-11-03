from __future__ import annotations

from typing import Any, Sequence

import pandas as pd

from .config import ARCHS, FAULTS, PROFILES

ORDERS = {"fault": FAULTS, "arch": ARCHS, "profile": PROFILES, "group_a": ARCHS, "group_b": ARCHS, "role": ("edge", "fog", "cloud", "router", "monitoring")}


def sort_frame(frame: pd.DataFrame, keys: Sequence[str]) -> pd.DataFrame:
    if frame.empty:
        return frame.reset_index(drop=True)
    work = frame.copy()
    columns = []
    for key in keys:
        if key not in work.columns:
            continue
        if key in ORDERS:
            order = {value: index for index, value in enumerate(ORDERS[key])}
            work[f"__{key}"] = work[key].map(lambda value: order.get(value, len(order)))
            columns.append(f"__{key}")
        columns.append(key)
    work = work.sort_values(columns, kind="mergesort")
    return work.drop(columns=[column for column in work.columns if column.startswith("__")]).reset_index(drop=True)


def counter_values(frame: pd.DataFrame | None, phase: str, metric: str, labels: str | None = None) -> float:
    if frame is None or frame.empty:
        return float("nan")
    rows = frame[(frame["phase"] == phase) & (frame["metric"] == metric)]
    if labels is not None:
        rows = rows[rows["labels"].fillna("") == labels]
    if rows.empty:
        return float("nan")
    return float(pd.to_numeric(rows["value"], errors="coerce").sum())


def pick_reference(frame: pd.DataFrame, keys: Sequence[str], wanted: Sequence[Any], weight: str) -> tuple[Any, ...] | None:
    if frame.empty:
        return None
    mask = pd.Series(True, index=frame.index)
    for key, value in zip(keys, wanted):
        mask &= frame[key] == value
    if mask.any():
        return tuple(wanted)
    totals = frame.groupby(list(keys), as_index=False)[weight].sum()
    totals = totals.sort_values([weight, *keys], ascending=[False] + [True] * len(keys), kind="mergesort")
    return tuple(totals.iloc[0][list(keys)])


def select(frame: pd.DataFrame, keys: Sequence[str], values: Sequence[Any] | None) -> pd.DataFrame:
    if values is None:
        return frame.iloc[0:0]
    mask = pd.Series(True, index=frame.index)
    for key, value in zip(keys, values):
        mask &= frame[key] == value
    return frame[mask]


def condition_text(devices: Any, interval_s: Any) -> str:
    return f"N={int(devices)}, {float(interval_s):g} s"
