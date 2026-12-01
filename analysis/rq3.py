from __future__ import annotations

from typing import Any, Mapping

import numpy as np
import pandas as pd

from . import field, panel, stats
from .common import condition_text, counter_values, pick_reference, select, sort_frame
from .config import ARCHS, RQ3, Params, PlacementTable, PowerModel, load_placement_table, load_power_model, vm_role
from .load import Dataset, Run
from .output import Output

GROUP_TRAFFIC = "rq3_traffic"
GROUP_RESOURCES = "rq3_resources"
GROUP_ANOMALY = "rq3_anomaly"
GROUP_INFERENCE = "rq3_inference"
GROUP_COMPUTE = "rq3b_compute_traffic"
CONDITION = ["arch", "profile", "devices", "interval_s"]
REFERENCE_KEYS = ["profile", "devices", "interval_s"]
SERVICE_SERIES = {"container_cpu_cores": "cpu_cores", "container_memory_bytes": "memory_bytes"}
OVERHEAD_SERIES = ("overhead_cadvisor_cpu_cores", "overhead_cadvisor_memory_bytes", "overhead_mosquitto_exporter_cpu_cores", "overhead_mosquitto_exporter_memory_bytes")
ROLES = ("edge", "fog", "cloud")
DECISION_SERVICE = "decision"
LOAD_GENERATOR_SERVICE = "vsensors"
LOAD_GENERATOR_ROLE = "load_generator"
LOAD_GENERATOR_W = f"{LOAD_GENERATOR_ROLE}_w_tahmini"
GENERATOR_VM_ROLE = "edge"
LOAD_GENERATOR_LABEL = panel.text("Load generator (vsensors), in no total", "Yük üreteci (vsensors), toplamlara dahil değil")
COMPUTE_COLUMNS = ("inference_ms", "decision_cpu_cores", "decision_memory_mb", "to_cloud_mb_per_h", "from_cloud_mb_per_h")
COMPUTE_BARS = (("inference_ms", "Inference / Çıkarım"), ("decision_cpu_cores", "Decision CPU / Karar CPU"), ("decision_memory_mb", "Decision memory / Karar belleği"), ("to_cloud_mb_per_h", "Traffic / Trafik"))


def _condition(run: Run) -> dict[str, Any]:
    return {"arch": run.arch, "profile": run.profile, "devices": run.devices, "interval_s": run.interval_s}


def _mean_table(rows: pd.DataFrame, keys: list[str], columns: tuple[str, ...], params: Params, tag: str) -> pd.DataFrame:
    result = []
    for key, part in rows.groupby(keys, sort=False):
        row: dict[str, Any] = {**dict(zip(keys, key)), "n_runs": part["run_id"].nunique()}
        for column in columns:
            mean, low, high = stats.bootstrap_mean_ci(part[column], seed=params.seed, key=(tag, column, *key), ci=params.ci, n_boot=params.n_boot)
            row.update({column: mean, f"{column}_lo": low, f"{column}_hi": high})
        result.append(row)
    names = [*keys, "n_runs"] + [f"{column}{suffix}" for column in columns for suffix in ("", "_lo", "_hi")]
    return sort_frame(pd.DataFrame(result, columns=names), keys)


def traffic_rows(ds: Dataset) -> pd.DataFrame:
    rows = []
    for run in ds.included("latency"):
        frame = ds.read(run, "router_counters.csv", GROUP_TRAFFIC)
        if frame is None:
            continue
        values = {}
        for iface in ("wan-a", "wan-b"):
            start = frame[(frame["phase"] == "start") & (frame["iface"] == iface)]
            end = frame[(frame["phase"] == "end") & (frame["iface"] == iface)]
            if not start.empty and not end.empty:
                values[iface] = float(end["tx_bytes"].iloc[0]) - float(start["tx_bytes"].iloc[0])
        if len(values) != 2:
            ds.issue(run, "error", "router_counters_incomplete", "router_counters.csv lacks a start or end row")
            continue
        hours = run.window_s / 3600.0
        rows.append({"run_id": run.run_id, **_condition(run), "rep": run.rep, "to_cloud_bytes": values["wan-b"], "from_cloud_bytes": values["wan-a"],
                     "to_cloud_mb_per_h": values["wan-b"] / 1e6 / hours, "from_cloud_mb_per_h": values["wan-a"] / 1e6 / hours})
    return sort_frame(pd.DataFrame(rows, columns=["run_id", *CONDITION, "rep", "to_cloud_bytes", "from_cloud_bytes", "to_cloud_mb_per_h", "from_cloud_mb_per_h"]), [*CONDITION, "rep"])


def _service_means(frame: pd.DataFrame) -> pd.DataFrame:
    selected = frame[frame["series"].isin(list(SERVICE_SERIES))]
    means = selected.assign(value=pd.to_numeric(selected["value"], errors="coerce")).groupby(["series", "vm", "service"], as_index=False)["value"].mean()
    return means.assign(role=means["vm"].map(vm_role))


def service_totals(frame: pd.DataFrame) -> pd.DataFrame:
    means = _service_means(frame)
    generator = means["service"] == LOAD_GENERATOR_SERVICE
    parts = [means[~generator], means[generator].assign(value=0.0), means[generator].assign(role=LOAD_GENERATOR_ROLE)]
    totals = pd.concat(parts, ignore_index=True).groupby(["role", "series"], as_index=False)["value"].sum()
    return totals.pivot(index="role", columns="series", values="value").reset_index().rename(columns=SERVICE_SERIES)


def decision_usage(frame: pd.DataFrame, arch: str) -> dict[str, float]:
    means = _service_means(frame)
    active = means[(means["service"] == DECISION_SERVICE) & (means["role"] == arch)]
    totals = active.groupby("series")["value"].sum(min_count=1)
    return {"decision_cpu_cores": float(totals.get("container_cpu_cores", np.nan)), "decision_memory_mb": float(totals.get("container_memory_bytes", np.nan)) / 1e6}


def overhead_means(frame: pd.DataFrame) -> pd.DataFrame:
    selected = frame[frame["series"].isin(OVERHEAD_SERIES)]
    return selected.assign(value=pd.to_numeric(selected["value"], errors="coerce")).groupby(["series", "vm", "service"], as_index=False)["value"].mean()


def vm_means(frame: pd.DataFrame) -> pd.DataFrame:
    selected = frame[frame["series"].astype(str).str.startswith("vm_")]
    return selected.assign(value=pd.to_numeric(selected["value"], errors="coerce")).groupby(["series", "vm"], as_index=False)["value"].mean()


def load_generator_cores(frame: pd.DataFrame) -> dict[str, float]:
    means = _service_means(frame)
    selected = means[(means["service"] == LOAD_GENERATOR_SERVICE) & (means["series"] == "container_cpu_cores")].dropna(subset=["value"])
    return {str(vm): float(value) for vm, value in zip(selected["vm"], selected["value"])}


def energy_row(run: Run, vm_frame: pd.DataFrame, model: PowerModel, readings: float, generator_cores: Mapping[str, float], placement: PlacementTable) -> dict[str, Any]:
    cpu = vm_frame[vm_frame["series"] == "vm_cpu_pct"]
    watts: dict[str, float] = {}
    generator_w = 0.0
    for _, row in cpu.iterrows():
        role = vm_role(row["vm"])
        if role not in model.vm_vcpus:
            continue
        machine_w = model.watts(role, float(row["value"]))
        if role == GENERATOR_VM_ROLE:
            if not placement.runs_architecture_service(run.arch, role):
                share = machine_w
            elif row["vm"] in generator_cores:
                share = min(model.core_watts(generator_cores[row["vm"]]), max(0.0, machine_w - model.idle_watts(role)))
            else:
                share = np.nan
            generator_w += share
            machine_w -= share
        watts[role] = watts.get(role, 0.0) + machine_w
    included = [watts.get(role, np.nan) for role in model.roles_included]
    total = float(sum(included)) if all(np.isfinite(included)) else np.nan
    row: dict[str, Any] = {"run_id": run.run_id, **_condition(run), "rep": run.rep}
    for role in model.roles_included + model.roles_separate:
        row[f"{role}_w_tahmini"] = watts.get(role, np.nan)
    row[LOAD_GENERATOR_W] = generator_w if GENERATOR_VM_ROLE in watts else np.nan
    row["total_w_tahmini"] = total
    energy_wh = total * run.window_s / 3600.0
    row["wh_per_1k_readings_tahmini"] = energy_wh / readings * 1000 if readings > 0 else np.nan
    return row


def resources(ds: Dataset, model: PowerModel, placement: PlacementTable) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    role_rows, overhead_rows, vm_rows, energy_rows, decision_rows = [], [], [], [], []
    for run in ds.included("latency"):
        frame = ds.read(run, "resources.csv", GROUP_RESOURCES)
        if frame is None:
            continue
        base = {"run_id": run.run_id, **_condition(run), "rep": run.rep}
        decision_rows.append({"run_id": run.run_id, **decision_usage(frame, run.arch)})
        for _, row in service_totals(frame).iterrows():
            role_rows.append({**base, "role": row["role"], "cpu_cores": row.get("cpu_cores", np.nan), "memory_mb": row.get("memory_bytes", np.nan) / 1e6})
        for _, row in overhead_means(frame).iterrows():
            overhead_rows.append({**base, "series": row["series"], "vm": row["vm"], "service": row["service"], "value": row["value"]})
        machines = vm_means(frame)
        for _, row in machines.iterrows():
            vm_rows.append({**base, "series": row["series"], "vm": row["vm"], "value": row["value"]})
        metrics = ds.read(run, "service_metrics.csv", GROUP_RESOURCES)
        readings = counter_values(metrics, "end", "decision_messages_total", "kind=sensor,result=ok") - counter_values(metrics, "start", "decision_messages_total", "kind=sensor,result=ok")
        energy = energy_row(run, machines, model, readings, load_generator_cores(frame), placement)
        if not np.isfinite(energy["total_w_tahmini"]):
            ds.issue(run, "warning", "no_vm_cpu", "resources.csv lacks vm_cpu_pct for a role of the power total, or the vsensors CPU of an Edge VM")
        energy_rows.append(energy)
    role_columns = ["run_id", *CONDITION, "rep", "role", "cpu_cores", "memory_mb"]
    energy_columns = ["run_id", *CONDITION, "rep"] + [f"{role}_w_tahmini" for role in model.roles_included + model.roles_separate] + [LOAD_GENERATOR_W, "total_w_tahmini", "wh_per_1k_readings_tahmini"]
    return (sort_frame(pd.DataFrame(role_rows, columns=role_columns), [*CONDITION, "rep", "role"]),
            sort_frame(pd.DataFrame(overhead_rows, columns=["run_id", *CONDITION, "rep", "series", "vm", "service", "value"]), [*CONDITION, "rep", "series", "vm"]),
            sort_frame(pd.DataFrame(vm_rows, columns=["run_id", *CONDITION, "rep", "series", "vm", "value"]), [*CONDITION, "rep", "series", "vm"]),
            sort_frame(pd.DataFrame(energy_rows, columns=energy_columns), [*CONDITION, "rep"]),
            pd.DataFrame(decision_rows, columns=["run_id", "decision_cpu_cores", "decision_memory_mb"]))


def energy_summary(runs: pd.DataFrame, model: PowerModel, params: Params) -> pd.DataFrame:
    rows = []
    for key, part in runs.groupby(CONDITION, sort=False):
        row: dict[str, Any] = {**dict(zip(CONDITION, key)), "n_runs": len(part)}
        for role in model.roles_included + model.roles_separate:
            row[f"{role}_w_tahmini"] = float(part[f"{role}_w_tahmini"].mean())
        row[LOAD_GENERATOR_W] = float(part[LOAD_GENERATOR_W].mean())
        mean, low, high = stats.bootstrap_mean_ci(part["total_w_tahmini"], seed=params.seed, key=("energy", *key), ci=params.ci, n_boot=params.n_boot)
        row.update(total_w_tahmini=mean, total_w_lo_tahmini=low, total_w_hi_tahmini=high, wh_per_1k_readings_tahmini=float(part["wh_per_1k_readings_tahmini"].mean()))
        rows.append(row)
    columns = [*CONDITION, "n_runs"] + [f"{role}_w_tahmini" for role in model.roles_included + model.roles_separate] + [LOAD_GENERATOR_W, "total_w_tahmini", "total_w_lo_tahmini", "total_w_hi_tahmini", "wh_per_1k_readings_tahmini"]
    return sort_frame(pd.DataFrame(rows, columns=columns), CONDITION)


def _is_true(column: pd.Series) -> pd.Series:
    return column.astype(str).str.lower() == "true"


def prf(tp: float, fp: float, fn: float) -> dict[str, float]:
    if tp + fn <= 0:
        return {"precision": np.nan, "recall": np.nan, "f1": np.nan}
    return {"precision": tp / (tp + fp) if tp + fp > 0 else np.nan, "recall": tp / (tp + fn), "f1": 2 * tp / (2 * tp + fp + fn)}


def _prefixed(prefix: str, values: dict[str, float], suffix: str = "") -> dict[str, float]:
    return {f"{prefix}_{name}{suffix}": value for name, value in values.items()}


def false_alarm_events(normal_flags: pd.DataFrame) -> int:
    events = 0
    for _, part in normal_flags.groupby("device_id", sort=False):
        ordered = np.sort(part["seq"].to_numpy())
        events += 1 + int((np.diff(ordered) != 1).sum())
    return events


def anomaly_counts(scores: pd.DataFrame, labels: pd.DataFrame, run_id: str, window_start: float, window_end: float) -> dict[str, float]:
    seq = pd.to_numeric(labels["seq"], errors="coerce").astype("Int64").astype(str)
    labelled = pd.DataFrame({"msg_id": run_id + "." + labels["device_id"].astype(str) + "." + seq, "device_id": labels["device_id"].astype(str),
                             "episode": labels["episode"].astype(str), "ts": pd.to_numeric(labels["ts"], errors="coerce")}).drop_duplicates("msg_id")
    scored = pd.DataFrame({"msg_id": scores["msg_id"].astype(str), "device_id": scores["device_id"].astype(str), "flag": _is_true(scores["is_anomaly"]).to_numpy()})
    scored = scored.assign(seq=pd.to_numeric(scored["msg_id"].str.rsplit(".", n=1).str[-1], errors="coerce"), truth=scored["msg_id"].isin(set(labelled["msg_id"])))
    tp, fp = int((scored["flag"] & scored["truth"]).sum()), int((scored["flag"] & ~scored["truth"]).sum())
    fn, tn = int((~scored["flag"] & scored["truth"]).sum()), int((~scored["flag"] & ~scored["truth"]).sum())
    total = len(scored)
    flag_rate = (tp + fp) / total if total else np.nan
    inside = labelled[(labelled["ts"] >= window_start) & (labelled["ts"] <= window_end)]
    joined = labelled.merge(scored[["msg_id", "flag"]], on="msg_id", how="inner")
    episodes = joined.groupby(["device_id", "episode"], sort=False)["flag"].agg(["size", "max"]) if not joined.empty else pd.DataFrame(columns=["size", "max"])
    scored_episodes = len(episodes)
    detected = int(episodes["max"].astype(bool).sum()) if scored_episodes else 0
    rate = flag_rate if np.isfinite(flag_rate) else 0.0
    return {"scored": total, "flagged": tp + fp, "flag_rate": flag_rate, "prevalence": (tp + fn) / total if total else np.nan,
            "tp": tp, "fp": fp, "fn": fn, "tn": tn, "labels_unscored": len(set(inside["msg_id"]) - set(scored["msg_id"])),
            "chance_tp": rate * (tp + fn), "chance_fp": rate * (fp + tn), "chance_fn": (1 - rate) * (tp + fn),
            "episodes_scored": scored_episodes, "episodes_labelled": inside.groupby(["device_id", "episode"]).ngroups if not inside.empty else 0,
            "episode_tp": detected, "episode_fn": scored_episodes - detected, "episode_fp": false_alarm_events(scored[scored["flag"] & ~scored["truth"]]),
            "chance_episode_tp": float((1 - (1 - rate) ** episodes["size"].to_numpy(dtype=float)).sum()) if scored_episodes else 0.0,
            "chance_episode_fp": (fp + tn) * rate * (1 - rate)}


COUNT_COLUMNS = ["scored", "flagged", "tp", "fp", "fn", "tn", "labels_unscored", "chance_tp", "chance_fp", "chance_fn", "episodes_labelled", "episodes_scored", "episode_tp", "episode_fn", "episode_fp",
                 "chance_episode_tp", "chance_episode_fp"]
SCORE_NAMES = ("precision", "recall", "f1")
RATE_COLUMNS = ["flag_rate", "prevalence"] + [f"point_{name}" for name in SCORE_NAMES] + [f"point_{name}_chance" for name in SCORE_NAMES] + [f"episode_{name}" for name in SCORE_NAMES] + [f"episode_{name}_chance" for name in SCORE_NAMES]


def anomaly_scores(counts: dict[str, float]) -> dict[str, float]:
    chance_episode_fn = counts["episodes_scored"] - counts["chance_episode_tp"]
    return {**_prefixed("point", prf(counts["tp"], counts["fp"], counts["fn"])),
            **_prefixed("point", prf(counts["chance_tp"], counts["chance_fp"], counts["chance_fn"]), "_chance"),
            **_prefixed("episode", prf(counts["episode_tp"], counts["episode_fp"], counts["episode_fn"])),
            **_prefixed("episode", prf(counts["chance_episode_tp"], counts["chance_episode_fp"], chance_episode_fn), "_chance")}


def anomaly_run(ds: Dataset, run: Run) -> dict[str, Any] | None:
    scores = ds.read(run, "anomaly.csv", GROUP_ANOMALY)
    if scores is None:
        return None
    moments = pd.to_numeric(scores["ts"], errors="coerce")
    scores = scores[(moments >= run.window_start) & (moments <= run.window_end)]
    base = {"run_id": run.run_id, **_condition(run), "rep": run.rep, "scored": len(scores), "decision_anomaly_dropped_total": run.dropped, "labels_file": ""}
    labels = ds.read(run, "labels.csv", GROUP_ANOMALY, required=False)
    if labels is None:
        partial = ds.read(run, "partial-labels.csv", GROUP_ANOMALY, required=False)
        base["labels_file"] = "partial-labels.csv" if partial is not None else ""
        ds.issue(run, "warning", "partial_labels" if partial is not None else "no_labels", "no complete labels.csv, precision, recall and F1 are not computed for this run")
        return base
    counts = anomaly_counts(scores, labels, run.run_id, run.window_start, run.window_end)
    if counts["episodes_scored"] == 0:
        ds.issue(run, "info", "no_scored_episode", "no labelled episode was scored in this run, its episode metrics are undefined, not zero")
    return {**base, **counts, "labels_file": "labels.csv", **anomaly_scores(counts)}


def anomaly_tables(ds: Dataset, params: Params) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = [row for row in (anomaly_run(ds, run) for run in ds.included("latency")) if row is not None]
    columns = ["run_id", *CONDITION, "rep", "decision_anomaly_dropped_total", "labels_file", *COUNT_COLUMNS, *RATE_COLUMNS]
    runs = sort_frame(pd.DataFrame(rows, columns=columns), [*CONDITION, "rep"])
    tiers = []
    for arch in ARCHS:
        part = runs[runs["arch"] == arch]
        if part.empty:
            continue
        labelled = part[part["labels_file"] == "labels.csv"]
        counts = {name: float(labelled[name].sum()) for name in COUNT_COLUMNS}
        scored_total = counts["scored"]
        row: dict[str, Any] = {"arch": arch, "n_runs": len(part), "n_runs_labelled": len(labelled), "runs_zero_scored_episodes": int((labelled["episodes_scored"] == 0).sum()), **counts,
                               "flag_rate": counts["flagged"] / scored_total if scored_total else np.nan, "prevalence": (counts["tp"] + counts["fn"]) / scored_total if scored_total else np.nan,
                               **anomaly_scores(counts), "decision_anomaly_dropped_total": float(part["decision_anomaly_dropped_total"].fillna(0).sum()),
                               "runs_with_dropped_scoring": int((part["decision_anomaly_dropped_total"].fillna(0) > 0).sum())}
        for level in ("point", "episode"):
            mean, low, high = stats.bootstrap_mean_ci(labelled[f"{level}_f1"], seed=params.seed, key=("f1", level, arch), ci=params.ci, n_boot=params.n_boot)
            row.update({f"{level}_f1_run_mean": mean, f"{level}_f1_run_lo": low, f"{level}_f1_run_hi": high, f"{level}_f1_runs_defined": int(labelled[f"{level}_f1"].notna().sum())})
        tiers.append(row)
    tier_columns = ["arch", "n_runs", "n_runs_labelled", "runs_zero_scored_episodes", *COUNT_COLUMNS, *RATE_COLUMNS, "point_f1_run_mean", "point_f1_run_lo", "point_f1_run_hi", "point_f1_runs_defined",
                    "episode_f1_run_mean", "episode_f1_run_lo", "episode_f1_run_hi", "episode_f1_runs_defined", "decision_anomaly_dropped_total", "runs_with_dropped_scoring"]
    return runs, pd.DataFrame(tiers, columns=tier_columns)


def inference_tables(ds: Dataset, params: Params) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = []
    for run in ds.included("latency"):
        metrics = ds.read(run, "service_metrics.csv", GROUP_INFERENCE)
        total = counter_values(metrics, "end", "decision_inference_seconds_sum") - counter_values(metrics, "start", "decision_inference_seconds_sum")
        count = counter_values(metrics, "end", "decision_inference_seconds_count") - counter_values(metrics, "start", "decision_inference_seconds_count")
        rows.append({"run_id": run.run_id, **_condition(run), "rep": run.rep, "samples": count, "inference_ms": 1000.0 * total / count if count > 0 else np.nan})
    runs = sort_frame(pd.DataFrame(rows, columns=["run_id", *CONDITION, "rep", "samples", "inference_ms"]), [*CONDITION, "rep"])
    tiers = []
    for arch in ARCHS:
        part = runs[runs["arch"] == arch]
        if part.empty:
            continue
        mean, low, high = stats.bootstrap_mean_ci(part["inference_ms"], seed=params.seed, key=("inference", arch), ci=params.ci, n_boot=params.n_boot)
        tiers.append({"arch": arch, "n_runs": len(part), "samples": float(part["samples"].sum()), "inference_ms": mean, "inference_ms_lo": low, "inference_ms_hi": high})
    return runs, pd.DataFrame(tiers, columns=["arch", "n_runs", "samples", "inference_ms", "inference_ms_lo", "inference_ms_hi"])


def compute_traffic_runs(traffic: pd.DataFrame, decision_rows: pd.DataFrame, inference_runs: pd.DataFrame) -> pd.DataFrame:
    merged = inference_runs[["run_id", *CONDITION, "rep", "inference_ms"]].merge(decision_rows, on="run_id", how="left")
    merged = merged.merge(traffic[["run_id", "to_cloud_mb_per_h", "from_cloud_mb_per_h"]], on="run_id", how="left")
    return sort_frame(merged[["run_id", *CONDITION, "rep", *COMPUTE_COLUMNS]], [*CONDITION, "rep"])


def _reference_text(reference: tuple[Any, ...] | None) -> str:
    return f"{reference[0]}, {condition_text(reference[1], reference[2])}" if reference else "no data"


def _compute_table(table: pd.DataFrame, reference: tuple[Any, ...] | None, dropped: str) -> dict[str, Any]:
    condition = _reference_text(reference)
    return panel.table_chart(
        "rq3b_compute_traffic_table", panel.text("RQ3b: computation and traffic of anomaly detection by architecture", "RQ3b: mimariye göre anomali tespitinin hesaplama ve trafik yükü"), "compute_traffic.csv", table,
        (("arch", "Architecture", "Mimari"), ("n_runs", "Runs", "Koşu"), ("inference_ms", "Inference (ms)", "Çıkarım (ms)"), ("decision_cpu_cores", "Decision CPU (cores)", "Karar CPU (çekirdek)"), ("decision_memory_mb", "Decision memory (MB)", "Karar belleği (MB)"),
         ("to_cloud_mb_per_h", "To cloud (MB/h)", "Buluta (MB/sa)"), ("from_cloud_mb_per_h", "From cloud (MB/h)", "Buluttan (MB/sa)")),
        note=panel.text(f"{condition}. Run means. CPU and memory: decision service only, Edge VMs summed in edge. Dropped scoring, all runs: {dropped}.",
                        f"{condition}. Koşu ortalamaları. CPU ve bellek: yalnızca karar servisi, edge'de Edge VM toplamı. Düşürülen skorlama, tüm koşular: {dropped}."))


def _compute_chart(table: pd.DataFrame, reference: tuple[Any, ...] | None) -> dict[str, Any]:
    largest = {column: table[column].max() for column, _ in COMPUTE_BARS}

    def share(value: Any, column: str) -> float | None:
        return 100.0 * float(value) / float(largest[column]) if np.isfinite(value) and largest[column] > 0 else None

    chart_series = []
    for _, row in table.iterrows():
        points = [panel.point(label, share(row[column], column), share(row[f"{column}_lo"], column), share(row[f"{column}_hi"], column)) for column, label in COMPUTE_BARS]
        chart_series.append(panel.series(row["arch"], panel.arch_label(row["arch"]), points))
    condition = _reference_text(reference)
    return panel.plot_chart("rq3b_compute_traffic_chart", "bar", panel.text("RQ3b: computation against traffic by architecture", "RQ3b: mimariye göre hesaplama ve trafik karşılaştırması"), "compute_traffic.csv",
                            panel.axis("Metric", "Ölçüt", scale="category"), panel.axis("Share of the largest architecture", "En büyük mimariye oranı", "%"), chart_series,
                            note=panel.text(f"{condition}. Each metric relative to its largest architecture; compare bars within a metric. CPU and memory are the decision service only. Traffic is to the cloud.",
                                            f"{condition}. Her ölçüt en büyük mimariye göre verilir; çubukları ölçüt içinde karşılaştırın. CPU ve bellek yalnızca karar servisidir. Trafik buluta gidendir."))


def _traffic_chart(summary: pd.DataFrame, profile: str, interval: float | None) -> dict[str, Any]:
    part = summary[(summary["profile"] == profile) & (summary["interval_s"] == interval)] if interval is not None else summary.iloc[0:0]
    chart_series = []
    for arch in ARCHS:
        subset = part[part["arch"] == arch].sort_values("devices")
        if not subset.empty:
            chart_series.append(panel.series(arch, panel.arch_label(arch), [panel.point(row["devices"], row["to_cloud_mb_per_h"], row["to_cloud_mb_per_h_lo"], row["to_cloud_mb_per_h_hi"]) for _, row in subset.iterrows()]))
    return panel.plot_chart("rq3_cloud_bytes_per_hour", "line", panel.text("Traffic to the cloud per hour", "Saatte buluta giden trafik"), "cloud_bytes.csv", panel.axis("Devices", "Cihaz sayısı", scale="log"),
                            panel.axis("Traffic", "Trafik", "MB/h"), chart_series, note=panel.text(f"Router wan-b tx, IP layer, profile {profile}. Mean over runs with bootstrap CI.", f"Router wan-b tx, IP katmanı, profil {profile}. Koşular üzerinden ortalama, bootstrap GA."))


def _role_chart(identifier: str, column: str, summary: pd.DataFrame, reference: tuple[Any, ...] | None, title: dict[str, str], y_axis: dict[str, Any]) -> dict[str, Any]:
    part = select(summary, REFERENCE_KEYS, reference)
    chart_series = []
    for role in (*ROLES, LOAD_GENERATOR_ROLE):
        subset = sort_frame(part[part["role"] == role], ["arch"])
        if not subset.empty:
            chart_series.append(panel.series(role, panel.arch_label(role, " VM") if role in ROLES else LOAD_GENERATOR_LABEL, [panel.point(row["arch"], row[column], row[f"{column}_lo"], row[f"{column}_hi"]) for _, row in subset.iterrows()]))
    condition = _reference_text(reference)
    return panel.plot_chart(identifier, "bar", title, "resources_roles.csv", panel.axis("Architecture", "Mimari", scale="category"), y_axis, chart_series,
                            note=panel.text(f"{condition}. vsensors is the load generator: own bars, in no total; Edge VM is 0 where nothing else runs. cAdvisor and exporter overhead: resources_overhead.csv.",
                                            f"{condition}. vsensors yük üretecidir: ayrı çubuk, hiçbir toplamda yok; başka servis yoksa Edge VM 0'dır. cAdvisor ve exporter yükü: resources_overhead.csv."))


def _energy_chart(summary: pd.DataFrame, reference: tuple[Any, ...] | None) -> dict[str, Any]:
    part = sort_frame(select(summary, REFERENCE_KEYS, reference), ["arch"])
    total = panel.series("total", panel.text("Edge + Fog + Cloud total", "Edge + Fog + Cloud toplamı"), [panel.point(row["arch"], row["total_w_tahmini"], row["total_w_lo_tahmini"], row["total_w_hi_tahmini"]) for _, row in part.iterrows()])
    router = panel.series("router", panel.text("Router VM, not in the total", "Router VM, toplama dahil değil"), [panel.point(row["arch"], row["router_w_tahmini"]) for _, row in part.iterrows()])
    generator = panel.series(LOAD_GENERATOR_ROLE, panel.text("Load generator, not in the total", "Yük üreteci, toplama dahil değil"), [panel.point(row["arch"], row[LOAD_GENERATOR_W]) for _, row in part.iterrows()])
    condition = _reference_text(reference)
    return panel.plot_chart("rq3_server_energy_estimated", "bar", panel.text("Server power", "Sunucu gücü"), "server_energy_tahmini.csv", panel.axis("Architecture", "Mimari", scale="category"), panel.axis("Power", "Güç", "W"),
                            [total, router, generator] if not part.empty else [], estimated=True,
                            note=panel.text(f"{condition}. Linear model, 3 W idle, 9 W full per vCPU. An estimate. Load generator: vsensors CPU in edge, the whole Edge VMs in fog and cloud. Monitoring excluded.", f"{condition}. Doğrusal model, vCPU başına 3 W boşta, 9 W tam yük. Tahmindir. Yük üreteci: edge'de vsensors CPU'su, fog ve cloud'da Edge VM'lerinin tamamı. Monitoring hariç."))


def _per_tier_text(table: pd.DataFrame, column: str) -> str:
    return ", ".join(f"{row['arch']} {int(row[column])}" for _, row in table.iterrows()) or "none"


def _anomaly_validity_table(table: pd.DataFrame) -> dict[str, Any]:
    return panel.table_chart(
        "rq3_anomaly_validity_table", panel.text("Validity check of anomaly detection, not a result", "Anomali tespiti geçerlilik kontrolü, sonuç değil"), "anomaly_validity.csv", table,
        (("arch", "Tier", "Katman"), ("scored", "Scored", "Skorlanan"), ("flag_rate", "Flag rate", "Bayrak oranı"), ("prevalence", "Labelled share", "Etiketli oran"), ("point_precision", "Point P", "Nokta K"), ("point_recall", "Point R", "Nokta D"),
         ("point_f1", "Point F1", "Nokta F1"), ("point_f1_chance", "Point F1 chance", "Nokta F1 şans"), ("episodes_scored", "Episodes", "Bölüm"), ("episode_precision", "Episode P", "Bölüm K"), ("episode_recall", "Episode R", "Bölüm D"),
         ("episode_f1", "Episode F1", "Bölüm F1"), ("episode_f1_chance", "Episode F1 chance", "Bölüm F1 şans"), ("runs_zero_scored_episodes", "Zero-episode runs", "Bölümsüz koşu"), ("decision_anomaly_dropped_total", "Dropped scoring", "Düşürülen skorlama")),
        note=panel.text("Checks the setup, does not compare architectures; near chance is expected, see docs/anomaly-detection.md. Pooled over labelled runs. Zero-episode runs never count as F1 0.",
                        "Düzeneği sınar, mimarileri karşılaştırmaz; şansa yakınlık beklenir, bkz. docs/anomaly-detection.md. Etiketli koşular üzerinden toplu. Bölümsüz koşular F1 0 sayılmaz."))


def _inference_chart(table: pd.DataFrame) -> dict[str, Any]:
    chart_series = [panel.series(row["arch"], panel.arch_label(row["arch"], f" (runs={int(row['n_runs'])})"), [panel.point(row["arch"], row["inference_ms"], row["inference_ms_lo"], row["inference_ms_hi"])]) for _, row in table.iterrows()]
    return panel.plot_chart("rq3_inference_time", "bar", panel.text("Isolation Forest inference time by tier", "Katman başına Isolation Forest çıkarım süresi"), "inference.csv", panel.axis("Tier", "Katman", scale="category"), panel.axis("Mean inference", "Ortalama çıkarım", "ms"), chart_series,
                            note=panel.text("Mean of sum over count from the histogram, per run. Percentiles are not available from these counters.", "Histogramdan toplam bölü sayı, koşu başına. Bu sayaçlardan yüzdelik elde edilemez."))


def analyse(ds: Dataset, params: Params, out: Output) -> list[dict[str, Any]]:
    model = load_power_model()
    traffic = traffic_rows(ds)
    traffic_summary = _mean_table(traffic, CONDITION, ("to_cloud_mb_per_h", "from_cloud_mb_per_h"), params, "traffic")
    role_rows, overhead, machines, energy_runs, decision_rows = resources(ds, model, load_placement_table())
    roles = _mean_table(role_rows, [*CONDITION, "role"], ("cpu_cores", "memory_mb"), params, "roles")
    machine_table = machines.groupby([*CONDITION, "series", "vm"], as_index=False, sort=False).agg(n_runs=("run_id", "nunique"), mean=("value", "mean"))
    overhead_table = overhead.groupby([*CONDITION, "series", "vm", "service"], as_index=False, sort=False).agg(n_runs=("run_id", "nunique"), mean=("value", "mean"))
    energy_table = energy_summary(energy_runs, model, params)
    anomaly_runs, anomaly_table = anomaly_tables(ds, params)
    inference_runs, inference_table = inference_tables(ds, params)
    ds.reads[GROUP_COMPUTE] = set().union(*(ds.reads.get(group, set()) for group in (GROUP_TRAFFIC, GROUP_RESOURCES, GROUP_INFERENCE)))
    compute_runs = compute_traffic_runs(traffic, decision_rows, inference_runs)
    compute_conditions = _mean_table(compute_runs, CONDITION, COMPUTE_COLUMNS, params, "compute_traffic")
    wanted = [params.ref_profile, params.ref_devices, params.ref_interval_s]
    compute_reference = pick_reference(compute_conditions, REFERENCE_KEYS, wanted, "n_runs")
    compute_table = sort_frame(select(compute_conditions, REFERENCE_KEYS, compute_reference), ["arch"])
    for name, frame, group, description in (
        ("compute_traffic", compute_table, GROUP_COMPUTE, "RQ3b main table: inference time, decision service CPU and memory, and traffic per architecture at the reference condition"),
        ("compute_traffic_conditions", compute_conditions, GROUP_COMPUTE, "RQ3b: inference time, decision service CPU and memory, and traffic by condition"),
        ("compute_traffic_runs", compute_runs, GROUP_COMPUTE, "RQ3b, per run: inference time, CPU and memory of the decision service of the placement, traffic"),
        ("cloud_bytes_runs", traffic, GROUP_TRAFFIC, "Per run: bytes to and from the cloud over the window, router counters"),
        ("cloud_bytes", traffic_summary, GROUP_TRAFFIC, "Traffic to and from the cloud per hour by condition"),
        ("resources_roles", roles, GROUP_RESOURCES, "CPU cores and memory of the Compose services by VM role, overhead rows excluded. vsensors is the load_generator row, in no role total"),
        ("resources_overhead", overhead_table, GROUP_RESOURCES, "cAdvisor and mosquitto-exporter load, reported apart from the service totals"),
        ("resources_vm", machine_table, GROUP_RESOURCES, "VM level CPU, memory and network means"),
        ("server_energy_runs_tahmini", energy_runs, GROUP_RESOURCES, "Estimated server power per run from power_model.json"),
        ("server_energy_tahmini", energy_table, GROUP_RESOURCES, "Estimated server power by condition; router and monitoring are separate and not in the total"),
        ("anomaly_validity_runs", anomaly_runs, GROUP_ANOMALY, "Validity check, not a result. Per run: confusion counts against labels and dropped scoring"),
        ("anomaly_validity", anomaly_table, GROUP_ANOMALY, "Validity check, not a result. Point and episode precision, recall, F1 per tier, flag rate, chance baseline, zero-episode runs, decision_anomaly_dropped_total"),
        ("inference_runs", inference_runs, GROUP_INFERENCE, "Mean inference time per run from the decision histogram"),
        ("inference", inference_table, GROUP_INFERENCE, "Mean inference time per tier"),
    ):
        out.table(RQ3, name, frame, group=group, description=description)
    profile = params.ref_profile if (traffic_summary["profile"] == params.ref_profile).any() or traffic_summary.empty else str(traffic_summary["profile"].iloc[0])
    interval = None
    if not traffic_summary.empty:
        interval = params.ref_interval_s if (traffic_summary["interval_s"] == params.ref_interval_s).any() else float(traffic_summary["interval_s"].min())
    role_reference = pick_reference(roles, REFERENCE_KEYS, wanted, "n_runs")
    energy_reference = pick_reference(energy_table, REFERENCE_KEYS, wanted, "n_runs")
    charts = [
        _compute_table(compute_table, compute_reference, _per_tier_text(anomaly_table, "decision_anomaly_dropped_total")),
        _compute_chart(compute_table, compute_reference),
        _inference_chart(inference_table),
        _traffic_chart(traffic_summary, profile, interval),
        _role_chart("rq3_cpu", "cpu_cores", roles, role_reference, panel.text("CPU of the services by VM role", "VM rolüne göre servis CPU'su"), panel.axis("CPU", "CPU", "cores")),
        _role_chart("rq3_memory", "memory_mb", roles, role_reference, panel.text("Memory of the services by VM role", "VM rolüne göre servis belleği"), panel.axis("Working set", "Çalışma kümesi", "MB")),
        _energy_chart(energy_table, energy_reference),
    ]
    f1_runs, f1_table = field.f1_tables(ds, params)
    out.table(RQ3, "field_f1_runs", f1_runs, group=field.GROUP_F1, description="Field F1, per run: node energy, latency, traffic, link outages. " + field.OUTAGE_NOTE)
    out.table(RQ3, "field_f1_weak_check", field.f1_weak_check(f1_runs), group=field.GROUP_F1,
              description="Field F1 weak runs: 6 dB check per direction and weakened true, false or unknown; unknown runs first")
    out.table(RQ3, "field_f1", f1_table, group=field.GROUP_F1, description="Field F1: architecture by TLS and Wi-Fi level, physical system only, TLS extra from normal Wi-Fi only")
    out.table(RQ3, "field_f1_wifi", field.f1_wifi_table(f1_runs, params), group=field.GROUP_F1,
              description="Field F1 without TLS: weak against normal Wi-Fi per architecture, run-level permutation test and Cliff's delta. " + field.OUTAGE_NOTE)
    out.table(RQ3, "field_sensors", field.sensor_summary(ds), group=field.GROUP_SENSORS, description="Field sensor values, unmeasured fields stay empty")
    for (label, profile), variant in ds.hub_variants("f1").items():
        name = field.variant_name(label, profile)
        variant_runs, variant_table = field.f1_tables(ds, params, variant)
        out.table(RQ3, f"field_f1_{name}_runs", variant_runs, group=field.GROUP_F1, description=f"Field F1 with hub_label {label}, hub_profile {profile}: kept apart from the main campaign. " + field.OUTAGE_NOTE)
        out.table(RQ3, f"field_f1_{name}", variant_table, group=field.GROUP_F1, description=f"Field F1 with hub_label {label}, hub_profile {profile}, by architecture")
    hub_runs, hub_table = field.hub_power_table(ds, params)
    if not hub_runs.empty:
        out.table(RQ3, "field_hub_power_runs", hub_runs, group=field.GROUP_F1, description="Hub power per run in the measurement window, by source; idle_w from run.py hub-idle with the containers stopped")
        out.table(RQ3, "field_hub_power", hub_table, group=field.GROUP_F1,
                  description="Hub power by hub_label, hub_profile, architecture and source: mean and mean minus idle, bootstrap 95 % CI over runs")
        blocks = field.hub_power_blocks(hub_runs, field.idle_references(ds.root))
        if not blocks.empty:
            out.table(RQ3, "field_hub_power_blocks", blocks, group=field.GROUP_F1,
                      description="Block effect of the battery runs: per battery block the battery % at its start (highest start of its runs) and end, the block idle from --idle-per-block, "
                                  "and the mean hub power per architecture; a trend across blocks for every architecture points to the battery level, not the architecture")
    charts.append(field.f1_chart(f1_table))
    charts.append(_anomaly_validity_table(anomaly_table))
    return charts
