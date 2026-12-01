from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import panel, stats
from .common import sort_frame
from .config import FAULTS, Params
from .load import Dataset, Run

GROUP_F1 = "field_f1"
GROUP_F2 = "field_f2"
GROUP_SENSORS = "field_sensors"
MEASURED_FIELDS = ("soil_moisture", "soil_moisture_30", "soil_temp_c", "temp_c", "humidity", "pressure_hpa", "lux", "rain")
FAULT_SEPARATOR = ";"
FAULT_EVENTS = {"wan": ("wan_down", "wan_up"), "hub": ("link_lost", "link_back"), "node": ("node_lost", "node_back")}
SAFETY_SUFFIXES = (".link_lost", ".max_run", ".no_flow")
LINK_LOST_SUFFIX = ".link_lost"
LINK_LOST_ARCHES = ("fog", "cloud")
LINK_LOST_FAULTS = ("hub",)
NOT_APPLICABLE = "n/a"
ENERGY_NODE = "n1"
F1_MEANS = ("n1_mwh_per_h", "n1_mean_power_mw", "latency_p50_ms", "latency_p95_ms", "field_exit_mb_per_h", "wan_rx_mb_per_h", "mgmt_mb_per_h", "wifi_mb_per_h", "wan_messages_per_h",
            "n1_downlink_rssi_dbm", "n1_uplink_rssi_dbm", "n1_link_lost", "n1_down_total_s", "n1_down_max_s")
WIFI_NORMAL = "normal"
WIFI_WEAK = "weak"
WIFI_COMPARED = ("n1_mwh_per_h", "n1_mean_power_mw", "latency_p50_ms", "latency_p95_ms", "wifi_mb_per_h", "n1_downlink_rssi_dbm", "n1_uplink_rssi_dbm", "n1_link_lost",
                 "n1_down_total_s", "n1_down_max_s")
WEAKENED_TRUE = "true"
WEAKENED_FALSE = "false"
WEAKENED_UNKNOWN = "unknown"
OUTAGE_NOTE = ("Outage: from link_lost.ts (node clock) to the next broker arrival rx_ts of that node (hub clock), both synced to the hub chrony; "
               "it starts when the node noticed the loss, not when the link failed.")
RSSI_DIRECTIONS = (("downlink", "n1_downlink_rssi_dbm"), ("uplink", "n1_uplink_rssi_dbm"))
RSSI_LOWERED_DB = 6.0
WIFI_PS_NONE = "none"
WIFI_PS_COLUMNS = ["n1_wifi_ps", "n2_wifi_ps", "wifi_ps_ok"]
F1_RUN_COLUMNS = ["run_id", "arch", "tls", "wifi", "rep", "stimulus", "method", "block", "power_samples", "covered_s", "gap_s", "n1_mwh_per_h", "n1_mean_power_mw", "n_results", "latency_p50_ms",
                  "latency_p95_ms", "field_exit_mb_per_h", "wan_rx_mb_per_h", "mgmt_mb_per_h", "wifi_mb_per_h", "wan_messages_per_h", "n1_downlink_rssi_dbm", "n2_downlink_rssi_dbm",
                  "n1_uplink_rssi_dbm", "n2_uplink_rssi_dbm", "n1_link_lost", "n2_link_lost", "n1_down_total_s", "n1_down_max_s", "n2_down_total_s", "n2_down_max_s",
                  "n1_tx_retries", "n1_tx_failed", "uplink_state", *WIFI_PS_COLUMNS]
LOWERED_COLUMNS = ["downlink_lowered", "uplink_lowered", "weakened", "weakened_reason"]
F1_RUN_COLUMNS = F1_RUN_COLUMNS + LOWERED_COLUMNS
WEAK_CHECK_COLUMNS = ["run_id", "arch", "rep", "method", "uplink_state", "n1_downlink_rssi_dbm", "n1_uplink_rssi_dbm", "downlink_lowered", "uplink_lowered", "weakened", "weakened_reason"]
OUTAGE_COLUMNS = ["n1_link_lost", "n1_down_total_s", "n1_down_max_s", "n2_link_lost", "n2_down_total_s", "n2_down_max_s"]
WIFI_COLUMNS = ["arch", "metric", "n_normal", "n_weak", "normal", "normal_lo", "normal_hi", "weak", "weak_lo", "weak_hi", "weak_minus_normal", "p_exact", "p_method", "cliffs_delta", "effect"]
F2_MEANS = ("decisions_during_fault", "safety_events", "pump_open_s", "lost_readings", "loss_pct", "detection_s", "recovery_s")


def measured_rows(frame: pd.DataFrame) -> list[tuple[str, str, np.ndarray]]:
    rows = []
    for device in sorted(frame["device_id"].unique()):
        part = frame[frame["device_id"] == device]
        for name in MEASURED_FIELDS:
            if name not in part.columns:
                continue
            values = stats.clean(pd.to_numeric(part[name], errors="coerce"))
            if values.size:
                rows.append((device, name, values))
    return rows


def fault_counts(frame: pd.DataFrame) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    if "sensor_faults" not in frame.columns:
        return counts
    for device, cell in zip(frame["device_id"], frame["sensor_faults"]):
        if isinstance(cell, str):
            for name in cell.split(FAULT_SEPARATOR):
                if name:
                    counts[(device, name)] = counts.get((device, name), 0) + 1
    return counts


def link_lost_applies(fault: str, arch: str) -> bool:
    return fault in LINK_LOST_FAULTS and arch in LINK_LOST_ARCHES


def stimulus_run(run: Run) -> bool:
    config = run.meta.get("config") if isinstance(run.meta.get("config"), dict) else {}
    return bool(config.get("stimulus"))


def real_probe(frame: pd.DataFrame) -> pd.DataFrame:
    if "stimulus" not in frame.columns or "soil_moisture" not in frame.columns:
        return frame
    flagged = frame["stimulus"].astype(str).str.lower() == "true"
    if not flagged.any():
        return frame
    frame = frame.copy()
    probe = pd.to_numeric(frame["probe_moisture"], errors="coerce") if "probe_moisture" in frame.columns else pd.Series(np.nan, index=frame.index)
    frame["soil_moisture"] = frame["soil_moisture"].astype(object)
    frame.loc[flagged, "soil_moisture"] = probe[flagged]
    return frame


def sensor_summary(ds: Dataset) -> pd.DataFrame:
    parts = []
    for run in ds.included("f1") + ds.included("f2"):
        frame = ds.read(run, "readings.csv", GROUP_SENSORS)
        if frame is not None:
            inside = pd.to_numeric(frame["ts"], errors="coerce").between(run.window_start, run.window_end)
            parts.append(real_probe(frame[inside]).assign(field_matrix=run.matrix))
    rows = []
    if parts:
        joined = pd.concat(parts, ignore_index=True)
        for matrix in sorted(joined["field_matrix"].unique()):
            part = joined[joined["field_matrix"] == matrix]
            measured = {(device, name): values for device, name, values in measured_rows(part)}
            faults = fault_counts(part)
            for device in sorted(part["device_id"].unique()):
                for name in MEASURED_FIELDS:
                    values = measured.get((device, name))
                    count = faults.get((device, name), 0)
                    if values is not None:
                        rows.append({"matrix": matrix, "device_id": device, "field": name, "n": values.size, "mean": float(values.mean()), "min": float(values.min()), "max": float(values.max()), "faults": count})
                    elif count:
                        rows.append({"matrix": matrix, "device_id": device, "field": name, "n": 0, "mean": np.nan, "min": np.nan, "max": np.nan, "faults": count})
    return pd.DataFrame(rows, columns=["matrix", "device_id", "field", "n", "mean", "min", "max", "faults"])


def _section(meta: Any, name: str) -> dict[str, Any]:
    value = meta.get(name) if isinstance(meta, dict) else None
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else np.nan


def _uplink(stations: dict[str, Any], node: str) -> float:
    values = []
    for moment in ("start", "end"):
        station = _section(_section(stations, moment), node)
        value = _number(station.get("signal_avg_dbm", station.get("signal_dbm")))
        if np.isfinite(value):
            values.append(value)
    return float(np.mean(values)) if values else np.nan


def _station_delta(stations: dict[str, Any], node: str, key: str) -> float:
    start = _number(_section(_section(stations, "start"), node).get(key))
    end = _number(_section(_section(stations, "end"), node).get(key))
    return end - start if np.isfinite(start) and np.isfinite(end) else np.nan


def outage_values(run: Run) -> dict[str, Any]:
    outages = _section(run.meta, "link_outages")
    values: dict[str, Any] = {}
    for node in ("n1", "n2"):
        part = _section(outages, node)
        values[f"{node}_link_lost"] = _number(part.get("link_lost"))
        values[f"{node}_down_total_s"] = _number(part.get("down_total_s"))
        values[f"{node}_down_max_s"] = _number(part.get("down_max_s"))
    return values


def uplink_state(run: Run) -> str:
    link = _section(run.meta, "wifi_link")
    if link.get("uplink_measured") is False:
        return "unmeasured"
    stations = _section(link, "stations")
    samples = [_section(_section(stations, moment), ENERGY_NODE) for moment in ("start", "end")]
    present = [np.isfinite(_number(sample.get("signal_avg_dbm", sample.get("signal_dbm")))) for sample in samples]
    return "complete" if all(present) else "incomplete"


def link_values(run: Run) -> dict[str, Any]:
    link = _section(run.meta, "wifi_link")
    window = _section(link, "window")
    stations = _section(link, "stations")
    values: dict[str, Any] = {"method": link.get("method") or "", "block": bool(link.get("block")), "uplink_state": uplink_state(run)}
    outages = outage_values(run)
    for node in ("n1", "n2"):
        values[f"{node}_downlink_rssi_dbm"] = _number(_section(window, node).get("rssi_dbm"))
        values[f"{node}_uplink_rssi_dbm"] = _uplink(stations, node)
        values[f"{node}_link_lost"] = outages[f"{node}_link_lost"] if np.isfinite(outages[f"{node}_link_lost"]) else _number(_section(window, node).get("link_lost"))
        values[f"{node}_down_total_s"] = outages[f"{node}_down_total_s"]
        values[f"{node}_down_max_s"] = outages[f"{node}_down_max_s"]
    values["n1_tx_retries"] = _station_delta(stations, "n1", "tx_retries")
    values["n1_tx_failed"] = _station_delta(stations, "n1", "tx_failed")
    return values


def wifi_ps_values(ds: Dataset, run: Run) -> dict[str, Any]:
    check = _section(run.meta, "firmware_check")
    values: dict[str, Any] = {}
    for node in ("n1", "n2"):
        mode = check.get(f"{node}_wifi_ps")
        values[f"{node}_wifi_ps"] = mode if isinstance(mode, str) and mode else ""
    known = {node: values[f"{node}_wifi_ps"] for node in ("n1", "n2") if values[f"{node}_wifi_ps"]}
    other = {node: mode for node, mode in known.items() if mode != WIFI_PS_NONE}
    if other:
        values["wifi_ps_ok"] = False
        ds.issue(run, "warning", "wifi_ps_not_none", "first heartbeat reports power save " + ", ".join(f"{node} {mode}" for node, mode in sorted(other.items())) + ", wanted none")
    elif len(known) < 2:
        values["wifi_ps_ok"] = None
        missing = sorted({"n1", "n2"} - set(known))
        ds.issue(run, "info", "wifi_ps_unknown", f"no wifi_ps in the first heartbeat of {', '.join(missing)}, firmware before the field-mikrotik change")
    else:
        values["wifi_ps_ok"] = True
    return values


def _f1_row(ds: Dataset, run: Run, params: Params) -> dict[str, Any] | None:
    power = ds.read(run, "power.csv", GROUP_F1)
    traffic = ds.read(run, "traffic.csv", GROUP_F1)
    results = ds.read(run, "results.csv", GROUP_F1)
    if power is None or traffic is None or traffic.empty:
        return None
    node = power[power["device_id"] == ENERGY_NODE]
    times = pd.to_numeric(node["ts"], errors="coerce")
    node = node[(times >= run.window_start) & (times <= run.window_end)]
    ordered = np.sort(stats.clean(pd.to_numeric(node["ts"], errors="coerce")))
    steps = np.diff(ordered)
    gap = params.max_gap_factor * float(np.median(steps)) if steps.size else None
    energy = stats.trapezoid_mwh(pd.to_numeric(node["ts"], errors="coerce"), pd.to_numeric(node["power_mw"], errors="coerce"), max_gap_s=gap)
    latency = np.array([])
    if results is not None:
        sensor = pd.to_numeric(results["t_sensor"], errors="coerce")
        latency = stats.clean(pd.to_numeric(results.loc[(sensor >= run.window_start) & (sensor <= run.window_end), "latency_ms"], errors="coerce"))
    p50, p95 = stats.percentiles(latency, (0.5, 0.95))
    row = traffic.iloc[0]
    hours = run.window_s / 3600.0
    megabytes = lambda column: float(pd.to_numeric(row[column], errors="coerce")) / 1e6 / hours  # noqa: E731
    wifi = (float(pd.to_numeric(row["wifi_tx_bytes"], errors="coerce")) + float(pd.to_numeric(row["wifi_rx_bytes"], errors="coerce"))) / 1e6 / hours
    return {"run_id": run.run_id, "arch": run.arch, "tls": run.tls, "wifi": run.wifi, "rep": run.rep, "stimulus": stimulus_run(run), **link_values(run), **wifi_ps_values(ds, run),
            "power_samples": energy["n"], "covered_s": energy["covered_s"], "gap_s": energy["gap_s"],
            "n1_mwh_per_h": energy["energy_mwh"] / energy["covered_s"] * 3600 if energy["covered_s"] > 0 else np.nan, "n1_mean_power_mw": energy["mean_power_mw"],
            "n_results": latency.size, "latency_p50_ms": p50, "latency_p95_ms": p95, "field_exit_mb_per_h": megabytes("wan_tx_bytes"), "wan_rx_mb_per_h": megabytes("wan_rx_bytes"),
            "mgmt_mb_per_h": megabytes("mgmt_bytes"), "wifi_mb_per_h": wifi, "wan_messages_per_h": float(pd.to_numeric(row["wan_messages"], errors="coerce")) / hours}


def _mark_weakened(ds: Dataset, runs: pd.DataFrame, by_id: dict[str, Run]) -> None:
    verdicts = pd.Series("", index=runs.index, dtype=object)
    reasons = pd.Series("", index=runs.index, dtype=object)
    for index, row in runs[runs["wifi"] == WIFI_WEAK].iterrows():
        used = [("downlink", row["downlink_lowered"], "no downlink RSSI or no normal run to compare")]
        if row["uplink_state"] == "unmeasured":
            ds.issue(by_id.get(row["run_id"]), "info", "uplink_unmeasured", "the access point is not managed by the hub, the 6 dB check uses the downlink only")
        elif row["uplink_state"] == "incomplete":
            used.append(("uplink", None, "the station sample at the start or the end is missing"))
        else:
            used.append(("uplink", row["uplink_lowered"], "no uplink RSSI or no normal run to compare"))
        known = {direction: flag for direction, flag, _ in used if isinstance(flag, (bool, np.bool_))}
        unknown = [f"{direction}: {why}" for direction, flag, why in used if direction not in known]
        if any(not bool(flag) for flag in known.values()):
            verdicts[index] = WEAKENED_FALSE
            reasons[index] = "less than 6 dB lower in " + ", ".join(direction for direction, flag in known.items() if not flag)
        elif unknown:
            verdicts[index] = WEAKENED_UNKNOWN
            reasons[index] = "; ".join(unknown)
            ds.issue(by_id.get(row["run_id"]), "warning", "weakened_unknown", reasons[index])
        else:
            verdicts[index] = WEAKENED_TRUE
            reasons[index] = "6 dB or more lower in " + ", ".join(known)
    runs["weakened"] = verdicts
    runs["weakened_reason"] = reasons


def f1_weak_check(runs: pd.DataFrame) -> pd.DataFrame:
    weak = runs[runs["wifi"] == WIFI_WEAK]
    order = {WEAKENED_UNKNOWN: 0, WEAKENED_FALSE: 1, WEAKENED_TRUE: 2}
    weak = weak.assign(_order=weak["weakened"].map(order)).sort_values(["_order", "arch", "rep"], kind="mergesort")
    return weak[WEAK_CHECK_COLUMNS].reset_index(drop=True)


def _mark_lowered(ds: Dataset, runs: pd.DataFrame, by_id: dict[str, Run]) -> None:
    for direction, column in RSSI_DIRECTIONS:
        flags = pd.Series(np.nan, index=runs.index, dtype=object)
        for index, row in runs[runs["wifi"] == WIFI_WEAK].iterrows():
            if direction == "uplink" and row["uplink_state"] == "unmeasured":
                continue
            normal = runs[(runs["arch"] == row["arch"]) & (runs["wifi"] == WIFI_NORMAL) & (~runs["tls"].astype(bool))][column]
            normal = stats.clean(pd.to_numeric(normal, errors="coerce"))
            value = row[column]
            if not normal.size or not np.isfinite(value):
                ds.issue(by_id.get(row["run_id"]), "warning", "rssi_unknown", f"{direction}: no RSSI to compare with the normal runs of {row['arch']}")
                continue
            median = float(np.median(normal))
            flags[index] = bool(value <= median - RSSI_LOWERED_DB)
            if not flags[index]:
                ds.issue(by_id.get(row["run_id"]), "warning", "rssi_not_lowered",
                         f"{direction}: weak {value:.1f} dBm, normal median of {row['arch']} {median:.1f} dBm, less than {RSSI_LOWERED_DB:.0f} dB lower")
        runs[f"{direction}_lowered"] = flags


def _note_block(ds: Dataset, runs: pd.DataFrame, by_id: dict[str, Run]) -> None:
    block = runs[(runs["wifi"] == WIFI_WEAK) & runs["block"].astype(bool)]
    if not block.empty:
        ds.issue(by_id.get(block["run_id"].iloc[0]), "info", "weak_block",
                 f"{len(block)} weak runs ran as one block after the normal runs (physical method): the Wi-Fi effect is not separated from an order or time effect")


def f1_tables(ds: Dataset, params: Params, runs_in: list[Run] | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    included = ds.included("f1") if runs_in is None else runs_in
    rows = [row for row in (_f1_row(ds, run, params) for run in included) if row is not None]
    runs = sort_frame(pd.DataFrame(rows, columns=F1_RUN_COLUMNS[:-len(LOWERED_COLUMNS)]), ["arch", "tls", "wifi", "rep"])
    by_id = {run.run_id: run for run in included}
    _mark_lowered(ds, runs, by_id)
    _mark_weakened(ds, runs, by_id)
    _note_block(ds, runs, by_id)
    aggregated = []
    for (arch, tls, wifi), part in runs.groupby(["arch", "tls", "wifi"], sort=False):
        row: dict[str, Any] = {"arch": arch, "tls": bool(tls), "wifi": wifi, "n_runs": len(part)}
        for column in F1_MEANS:
            mean, low, high = stats.bootstrap_mean_ci(part[column], seed=params.seed, key=("f1", column, arch, tls) if wifi == WIFI_NORMAL else ("f1", column, arch, tls, wifi),
                                                     ci=params.ci, n_boot=params.n_boot)
            row.update({column: mean, f"{column}_lo": low, f"{column}_hi": high})
        aggregated.append(row)
    summary_columns = ["arch", "tls", "wifi", "n_runs"] + [f"{name}{suffix}" for name in F1_MEANS for suffix in ("", "_lo", "_hi")]
    table = sort_frame(pd.DataFrame(aggregated, columns=summary_columns), ["arch", "tls", "wifi"])
    extras = {"tls_extra_latency_ms": "latency_p50_ms", "tls_extra_field_exit_mb_per_h": "field_exit_mb_per_h", "tls_extra_mwh_per_h": "n1_mwh_per_h"}
    for extra, column in extras.items():
        values = []
        for _, row in table.iterrows():
            plain = table[(table["arch"] == row["arch"]) & (~table["tls"].astype(bool)) & (table["wifi"] == WIFI_NORMAL)]
            values.append(row[column] - plain[column].iloc[0] if row["tls"] and row["wifi"] == WIFI_NORMAL and not plain.empty else np.nan)
        table[extra] = pd.Series(values, index=table.index, dtype=float)
    return runs, table


def f1_wifi_table(runs: pd.DataFrame, params: Params) -> pd.DataFrame:
    rows = []
    plain = runs[~runs["tls"].astype(bool)]
    for arch in [arch for arch in ("edge", "fog", "cloud") if arch in set(plain["arch"])]:
        part = plain[plain["arch"] == arch]
        normal, weak = part[part["wifi"] == WIFI_NORMAL], part[part["wifi"] == WIFI_WEAK]
        if weak.empty:
            continue
        for metric in WIFI_COMPARED:
            row: dict[str, Any] = {"arch": arch, "metric": metric, "n_normal": int(stats.clean(pd.to_numeric(normal[metric], errors="coerce")).size),
                                   "n_weak": int(stats.clean(pd.to_numeric(weak[metric], errors="coerce")).size)}
            for name, group in ((WIFI_NORMAL, normal), (WIFI_WEAK, weak)):
                mean, low, high = stats.bootstrap_mean_ci(group[metric], seed=params.seed, key=("f1_wifi", metric, arch, name), ci=params.ci, n_boot=params.n_boot)
                row.update({name: mean, f"{name}_lo": low, f"{name}_hi": high})
            row["weak_minus_normal"] = row[WIFI_WEAK] - row[WIFI_NORMAL]
            test = stats.kruskal_permutation({WIFI_NORMAL: normal[metric], WIFI_WEAK: weak[metric]}, seed=params.seed, key=("f1_wifi", metric, arch),
                                             exact_limit=params.perm_exact_limit, monte_carlo=params.perm_monte_carlo)
            delta = stats.cliffs_delta(weak[metric], normal[metric])
            row.update({"p_exact": test["p"], "p_method": test["method"], "cliffs_delta": delta, "effect": stats.cliffs_label(delta)})
            rows.append(row)
    return pd.DataFrame(rows, columns=WIFI_COLUMNS)


IDLE_DIR = "_idle"
HUB_POWER_FILE = "hub_power.csv"
HUB_POWER_SOURCES = ("battery", "rapl")
HUB_POWER_RUN_COLUMNS = ["run_id", "matrix", "hub_label", "hub_profile", "arch", "tls", "rep", "block_index", "source", "samples", "missing_ratio", "mean_w", "idle_w", "net_w",
                         "battery_start_pct", "battery_end_pct", "governor"]
HUB_POWER_COLUMNS = ["hub_label", "hub_profile", "arch", "source", "n_runs", "mean_w", "mean_w_lo", "mean_w_hi", "idle_w", "n_idle", "net_w", "net_w_lo", "net_w_hi"]
BLOCK_ARCHES = ("edge", "fog", "cloud")
HUB_POWER_BLOCK_COLUMNS = ["hub_label", "hub_profile", "source", "block_index", "n_runs", "battery_start_pct", "battery_end_pct", "block_idle_w",
                           *[f"mean_w_{arch}" for arch in BLOCK_ARCHES], "block_mean_w"]


def window_watts(frame: pd.DataFrame, source: str, start: float, end: float) -> tuple[float, int]:
    times = pd.to_numeric(frame["ts"], errors="coerce")
    part = frame[(times >= start) & (times <= end)]
    if source == "battery":
        values = stats.clean(pd.to_numeric(part["battery_w"], errors="coerce"))
        return (float(values.mean()) if values.size else np.nan), int(values.size)
    joules = pd.to_numeric(part["rapl_j"], errors="coerce")
    moments = pd.to_numeric(part["ts"], errors="coerce")
    valid = joules.notna() & moments.notna()
    if valid.sum() < 2:
        return np.nan, int(valid.sum())
    joules, moments = joules[valid], moments[valid]
    span = float(moments.iloc[-1] - moments.iloc[0])
    return (float(joules.iloc[-1] - joules.iloc[0]) / span if span > 0 else np.nan), int(valid.sum())


def _read_power(path: Path) -> pd.DataFrame | None:
    try:
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    except (OSError, ValueError, pd.errors.EmptyDataError):
        return None
    return frame if {"ts", "battery_w", "rapl_j"} <= set(frame.columns) else None


def idle_references(root: Path) -> pd.DataFrame:
    rows = []
    folder = root / IDLE_DIR
    for record_path in sorted(folder.glob("*/*/idle.json")) if folder.is_dir() else []:
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if record.get("valid") is False:
            continue
        frame = _read_power(record_path.parent / HUB_POWER_FILE)
        window = record.get("window") or {}
        if frame is None:
            continue
        for source in HUB_POWER_SOURCES:
            watts, samples = window_watts(frame, source, float(window.get("start", -np.inf)), float(window.get("end", np.inf)))
            if np.isfinite(watts):
                rows.append({"hub_label": record.get("hub_label", "desktop"), "hub_profile": record.get("hub_profile", "full"), "source": source, "idle_w": watts, "samples": samples,
                             "block_index": record.get("block_index"), "folder": record_path.parent.relative_to(root).as_posix()})
    return pd.DataFrame(rows, columns=["hub_label", "hub_profile", "source", "idle_w", "samples", "block_index", "folder"])


def hub_power_runs(ds: Dataset) -> pd.DataFrame:
    idle = idle_references(ds.root)
    rows = []
    for run in ds.field_runs():
        summary = _section(run.meta, "hub_power")
        if not summary:
            continue
        frame = ds.read(run, HUB_POWER_FILE, GROUP_F1 if run.kind == "f1" else GROUP_F2, required=False)
        if frame is None or "battery_w" not in frame.columns:
            ds.issue(run, "warning", "hub_power_missing", "meta.json has hub_power but the run has no hub_power.csv")
            continue
        governor = _section(run.meta, "cpu_governor").get("applied") or ""
        for source in HUB_POWER_SOURCES:
            if source not in (summary.get("sources") or []):
                continue
            watts, samples = window_watts(frame, source, run.window_start, run.window_end)
            if not np.isfinite(watts):
                continue
            match = idle[(idle["hub_label"] == run.hub_label) & (idle["hub_profile"] == run.hub_profile) & (idle["source"] == source)]
            idle_w = float(match["idle_w"].mean()) if not match.empty else np.nan
            rows.append({"run_id": run.run_id, "matrix": run.matrix, "hub_label": run.hub_label, "hub_profile": run.hub_profile, "arch": run.arch, "tls": run.tls, "rep": run.rep,
                         "block_index": run.meta.get("block_index"), "source": source, "samples": samples, "missing_ratio": summary.get("missing_ratio"), "mean_w": watts, "idle_w": idle_w, "net_w": watts - idle_w,
                         "battery_start_pct": summary.get("battery_start_pct"), "battery_end_pct": summary.get("battery_end_pct"), "governor": governor})
        if not summary.get("sources"):
            ds.issue(run, "info", "hub_power_no_source", "; ".join(f"{key}: {value}" for key, value in (summary.get("absent") or {}).items()))
    frame = pd.DataFrame(rows, columns=HUB_POWER_RUN_COLUMNS)
    return sort_frame(frame, ["hub_label", "hub_profile", "source", "arch", "rep"]) if not frame.empty else frame


def hub_power_table(ds: Dataset, params: Params) -> tuple[pd.DataFrame, pd.DataFrame]:
    runs = hub_power_runs(ds)
    idle = idle_references(ds.root)
    rows = []
    for (label, profile, source, arch), part in runs.groupby(["hub_label", "hub_profile", "source", "arch"], sort=True):
        mean, low, high = stats.bootstrap_mean_ci(part["mean_w"], seed=params.seed, key=("hub_power", label, profile, source, arch), ci=params.ci, n_boot=params.n_boot)
        net, net_low, net_high = stats.bootstrap_mean_ci(part["net_w"], seed=params.seed, key=("hub_power_net", label, profile, source, arch), ci=params.ci, n_boot=params.n_boot)
        match = idle[(idle["hub_label"] == label) & (idle["hub_profile"] == profile) & (idle["source"] == source)]
        rows.append({"hub_label": label, "hub_profile": profile, "arch": arch, "source": source, "n_runs": len(part), "mean_w": mean, "mean_w_lo": low, "mean_w_hi": high,
                     "idle_w": float(match["idle_w"].mean()) if not match.empty else np.nan, "n_idle": len(match), "net_w": net, "net_w_lo": net_low, "net_w_hi": net_high})
    return runs, pd.DataFrame(rows, columns=HUB_POWER_COLUMNS)


def hub_power_blocks(runs: pd.DataFrame, idle: pd.DataFrame) -> pd.DataFrame:
    blocked = runs[pd.to_numeric(runs["block_index"], errors="coerce").notna()] if not runs.empty else runs
    rows = []
    for (label, profile, source, block), part in blocked.groupby(["hub_label", "hub_profile", "source", "block_index"], sort=True):
        starts = pd.to_numeric(part["battery_start_pct"], errors="coerce").dropna()
        ends = pd.to_numeric(part["battery_end_pct"], errors="coerce").dropna()
        match = idle[(idle["hub_label"] == label) & (idle["hub_profile"] == profile) & (idle["source"] == source) & (pd.to_numeric(idle["block_index"], errors="coerce") == block)]
        row = {"hub_label": label, "hub_profile": profile, "source": source, "block_index": int(block), "n_runs": len(part),
               "battery_start_pct": float(starts.max()) if not starts.empty else np.nan, "battery_end_pct": float(ends.min()) if not ends.empty else np.nan,
               "block_idle_w": float(match["idle_w"].mean()) if not match.empty else np.nan, "block_mean_w": float(part["mean_w"].mean())}
        for arch in BLOCK_ARCHES:
            values = part.loc[part["arch"] == arch, "mean_w"]
            row[f"mean_w_{arch}"] = float(values.mean()) if not values.empty else np.nan
        rows.append(row)
    return pd.DataFrame(rows, columns=HUB_POWER_BLOCK_COLUMNS)


def variant_name(label: str, profile: str) -> str:
    return f"{label}_{profile}" if profile != "full" else label


def f1_chart(table: pd.DataFrame) -> dict[str, Any]:
    return panel.table_chart(
        "rq3_field_f1_table", panel.text("Field F1: node energy, TLS cost and data leaving the field", "Saha F1: düğüm enerjisi, TLS maliyeti ve sahadan çıkan veri"), "field_f1.csv", table,
        (("arch", "Architecture", "Mimari"), ("tls", "TLS", "TLS"), ("wifi", "Wi-Fi", "Wi-Fi"), ("n_runs", "Runs", "Koşu"), ("n1_mwh_per_h", "N1 mWh/h", "N1 mWh/saat"), ("latency_p50_ms", "p50 ms", "p50 ms"), ("latency_p95_ms", "p95 ms", "p95 ms"),
         ("field_exit_mb_per_h", "Leaving field MB/h", "Sahadan çıkan MB/saat"), ("wifi_mb_per_h", "Wi-Fi MB/h", "Wi-Fi MB/saat"), ("tls_extra_latency_ms", "TLS extra ms", "TLS ek ms"),
         ("tls_extra_field_exit_mb_per_h", "TLS extra MB/h", "TLS ek MB/saat"), ("tls_extra_mwh_per_h", "TLS extra mWh/h", "TLS ek mWh/saat")),
        note=panel.text("Physical system, never merged with virtual results. Leaving the field counts only Cloud:8883 traffic.", "Fiziksel sistem; sanal sonuçlarla birleştirilmez. Sahadan çıkan veri yalnızca Cloud:8883 trafiğidir."))


def pump_state(actuator: pd.DataFrame, start: float, end: float) -> tuple[str, float]:
    events = actuator.assign(ts=pd.to_numeric(actuator["ts"], errors="coerce")).sort_values("ts", kind="mergesort")
    state = "close"
    earlier = events[events["ts"] < start]
    if not earlier.empty:
        state = str(earlier["action"].iloc[-1])
    opened = 0.0
    moment = start
    for _, event in events[(events["ts"] >= start) & (events["ts"] <= end)].iterrows():
        if state == "open":
            opened += float(event["ts"]) - moment
        moment = float(event["ts"])
        state = str(event["action"])
    if state == "open":
        opened += end - moment
    return state, opened


def _first_after(events: pd.DataFrame, name: str, moment: float) -> float:
    times = pd.to_numeric(events.loc[events["event"] == name, "ts"], errors="coerce")
    times = times[times >= moment]
    return float(times.min() - moment) if not times.empty else np.nan


CAPTURE_COLUMNS = ["hub_capture_disconnects", "hub_capture_kept"]


def capture_values(ds: Dataset, run: Run) -> dict[str, Any]:
    hub = _section(_section(run.meta, "brokers"), "hub")
    disconnects = _number(hub.get("disconnects"))
    kept = bool(hub.get("connected_at_stop")) and disconnects == 0 if hub else None
    if run.fault == "wan" and hub and not kept:
        ds.issue(run, "warning", "monitoring_lost_hub",
                 f"the Monitoring capture of the hub broker dropped {disconnects:g} times or was not connected at the end during a WAN fault: the tunnel was hit, not only the Cloud")
    return {"hub_capture_disconnects": disconnects, "hub_capture_kept": kept}


def _f2_row(ds: Dataset, run: Run) -> dict[str, Any] | None:
    fault = ds.read(run, "fault.csv", GROUP_F2)
    actuator = ds.read(run, "actuator.csv", GROUP_F2)
    events = ds.read(run, "events.csv", GROUP_F2)
    readings = ds.read(run, "readings.csv", GROUP_F2)
    if fault is None or fault.empty or actuator is None or events is None or readings is None:
        return None
    start = float(pd.to_numeric(fault["start_ts"], errors="coerce").iloc[0])
    end = float(pd.to_numeric(fault["end_ts"], errors="coerce").iloc[0])
    if not np.isfinite(start) or not np.isfinite(end) or end <= start:
        ds.issue(run, "error", "no_fault_times", "fault.csv has no start and end time")
        return None
    pump = actuator[actuator["device_id"] == ENERGY_NODE]
    times = pd.to_numeric(pump["ts"], errors="coerce")
    inside = pump[(times >= start) & (times <= end)]
    safety = inside["msg_id"].astype(str).str.endswith(SAFETY_SUFFIXES)
    state, opened = pump_state(pump, start, end)
    expected = run.meta.get("expected_readings") if isinstance(run.meta.get("expected_readings"), dict) else None
    lost = loss = np.nan
    if expected:
        ts = pd.to_numeric(readings["ts"], errors="coerce")
        window = readings[(ts >= run.window_start) & (ts <= run.window_end)]
        received = window.drop_duplicates(["device_id", "msg_id"]).groupby("device_id").size().to_dict()
        lost = float(sum(max(0.0, float(count) - float(received.get(device, 0))) for device, count in expected.items()))
        total = float(sum(float(count) for count in expected.values()))
        loss = 100.0 * lost / total if total > 0 else np.nan
    else:
        ds.issue(run, "warning", "no_expected_readings", "meta.json has no expected_readings, data loss is unknown")
    down, up = FAULT_EVENTS[run.fault]
    detection = _first_after(events, down, start)
    if not np.isfinite(detection):
        ds.issue(run, "warning", "no_detection", f"no {down} event after the fault start, detection time is unknown")
    if link_lost_applies(run.fault, run.arch):
        closed = bool(inside["msg_id"].astype(str).str.endswith(LINK_LOST_SUFFIX).any())
        link_lost = "yes" if closed else "missing"
        if not closed:
            ds.issue(run, "warning", "no_link_lost", "the pump was not closed with .link_lost during the hub fault")
    else:
        link_lost = NOT_APPLICABLE
    return {"run_id": run.run_id, "fault": run.fault, "fault_s": run.fault_s, "arch": run.arch, "rep": run.rep, "stimulus": stimulus_run(run), "start_ts": start, "end_ts": end, "decisions_during_fault": int((~safety).sum()),
            "safety_events": int(safety.sum()), "link_lost_close": link_lost, "pump_state_at_end": state, "pump_open_s": opened, "lost_readings": lost, "loss_pct": loss,
            "detection_s": detection, "recovery_s": _first_after(events, up, end), **capture_values(ds, run), **outage_values(run), **wifi_ps_values(ds, run)}


def f2_tables(ds: Dataset, params: Params, runs_in: list[Run] | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = [row for row in (_f2_row(ds, run) for run in (ds.included("f2") if runs_in is None else runs_in)) if row is not None]
    columns = ["run_id", "fault", "fault_s", "arch", "rep", "stimulus", "start_ts", "end_ts", "decisions_during_fault", "safety_events", "link_lost_close", "pump_state_at_end", "pump_open_s", "lost_readings", "loss_pct", "detection_s", "recovery_s", *CAPTURE_COLUMNS, *OUTAGE_COLUMNS, *WIFI_PS_COLUMNS]
    runs = pd.DataFrame(rows, columns=columns)
    runs = sort_frame(runs, ["fault", "fault_s", "arch", "rep"])
    aggregated = []
    for fault in FAULTS:
        for (fault_s, arch), part in sort_frame(runs[runs["fault"] == fault], ["fault_s", "arch"]).groupby(["fault_s", "arch"], sort=False):
            applicable = link_lost_applies(fault, arch)
            row: dict[str, Any] = {"fault": fault, "fault_s": fault_s, "arch": arch, "n_runs": len(part),
                                   "pump_open_at_end_runs": int((part["pump_state_at_end"] == "open").sum()),
                                   "link_lost_close": f"{int((part['link_lost_close'] == 'yes').sum())}/{len(part)}" if applicable else NOT_APPLICABLE}
            for column in F2_MEANS:
                mean, low, high = stats.bootstrap_mean_ci(part[column], seed=params.seed, key=("f2", column, fault, fault_s, arch), ci=params.ci, n_boot=params.n_boot)
                row.update({column: mean, f"{column}_lo": low, f"{column}_hi": high})
            aggregated.append(row)
    summary_columns = ["fault", "fault_s", "arch", "n_runs", "pump_open_at_end_runs", "link_lost_close"] + [f"{name}{suffix}" for name in F2_MEANS for suffix in ("", "_lo", "_hi")]
    return runs, pd.DataFrame(aggregated, columns=summary_columns)


def f2_chart(table: pd.DataFrame) -> dict[str, Any]:
    return panel.table_chart(
        "rq2_field_f2_table", panel.text("Field F2: behaviour during component faults", "Saha F2: bileşen arızası sırasında davranış"), "field_f2.csv", table,
        (("fault", "Fault", "Arıza"), ("fault_s", "Length s", "Süre sn"), ("arch", "Architecture", "Mimari"), ("n_runs", "Runs", "Koşu"), ("decisions_during_fault", "Decisions", "Karar"),
         ("link_lost_close", ".link_lost close", ".link_lost kapanışı"), ("pump_open_s", "Pump open s", "Pompa açık sn"), ("pump_open_at_end_runs", "Runs with pump open at end", "Sonda pompa açık koşu"), ("lost_readings", "Lost readings", "Kayıp okuma"), ("loss_pct", "Loss %", "Kayıp %"),
         ("detection_s", "Detection s", "Algılama sn"), ("recovery_s", "Recovery s", "Toparlanma sn")),
        note=panel.text("Physical system, never merged with virtual results. .link_lost close: n/a where the design keeps the pump on the node (edge) or the link to the hub stays up (wan, node); not counted as missing.",
                        "Fiziksel sistem; sanal sonuçlarla birleştirilmez. .link_lost kapanışı: pompanın düğümde kaldığı (edge) ya da hub bağlantısının sürdüğü (wan, node) durumlarda uygulanamaz (n/a); eksik veri sayılmaz."))
