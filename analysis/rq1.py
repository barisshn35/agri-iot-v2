from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from . import panel, stats
from .common import condition_text, counter_values, pick_reference, select, sort_frame
from .config import ARCHS, PRIMARY_LIMIT, PROFILES, RQ1, Params, ScalabilityLimit, ScalabilityLimits
from .load import Dataset, Run
from .output import Output

GROUP = "rq1_latency"
CONDITION = ["arch", "profile", "devices", "interval_s"]
FAMILIES = (("arch", ["profile", "devices", "interval_s"]), ("profile", ["arch", "devices", "interval_s"]),
            ("arch_profile", ["devices", "interval_s"]))
LEVELS = (("message", "latency_ms", "messages"), ("run_p50", "run_p50_ms", "units"), ("run_p95", "run_p95_ms", "units"))
SORT_TESTS = ["test", "arch", "profile", "devices", "interval_s", "level", "group_a", "group_b"]


def apply_clock_rule(values: np.ndarray, tolerance_ms: float) -> tuple[np.ndarray, np.ndarray, int]:
    adjusted = np.asarray(values, dtype=float).copy()
    small = (adjusted < 0) & (adjusted >= -tolerance_ms)
    errors = adjusted < -tolerance_ms
    adjusted[small] = 0.0
    return adjusted, errors, int(small.sum())


def run_results(ds: Dataset, run: Run, params: Params, group: str, clock_rows: list[dict[str, Any]] | None = None) -> pd.DataFrame | None:
    frame = ds.read(run, "results.csv", group)
    if frame is None:
        return None
    for column in ("t_sensor", "t_decision", "t_actuator", "latency_ms", "decision_ms"):
        frame = frame.assign(**{column: pd.to_numeric(frame[column], errors="coerce")})
    frame = frame[(frame["t_sensor"] >= run.window_start) & (frame["t_sensor"] <= run.window_end)]
    latency, latency_errors, latency_clipped = apply_clock_rule(frame["latency_ms"].to_numpy(), params.clip_tol_ms)
    decision, decision_errors, decision_clipped = apply_clock_rule(frame["decision_ms"].to_numpy(), params.clip_tol_ms)
    if clock_rows is not None and (latency_errors.any() or latency_clipped or decision_errors.any() or decision_clipped):
        clock_rows.append({"run_id": run.run_id, "n": len(frame), "latency_clipped": latency_clipped,
                           "latency_errors": int(latency_errors.sum()), "decision_clipped": decision_clipped,
                           "decision_errors": int(decision_errors.sum())})
    kept = frame.assign(latency_ms=latency, decision_ms=decision)
    return kept[~latency_errors]


def message_frame(ds: Dataset, params: Params) -> tuple[pd.DataFrame, pd.DataFrame]:
    parts = []
    clock_rows: list[dict[str, Any]] = []
    for run in ds.included("latency"):
        frame = run_results(ds, run, params, GROUP, clock_rows)
        if frame is None:
            continue
        if frame.empty:
            ds.issue(run, "warning", "no_results_in_window", "results.csv has no record with t_sensor inside the window")
        parts.append(pd.DataFrame({"run_id": run.run_id, "arch": run.arch, "profile": run.profile, "devices": run.devices,
                                   "interval_s": run.interval_s, "rep": run.rep, "latency_ms": frame["latency_ms"].to_numpy(),
                                   "decision_ms": frame["decision_ms"].to_numpy()}))
    columns = ["run_id", "arch", "profile", "devices", "interval_s", "rep", "latency_ms", "decision_ms"]
    messages = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns)
    clock = pd.DataFrame(clock_rows, columns=["run_id", "n", "latency_clipped", "latency_errors", "decision_clipped", "decision_errors"])
    return messages, clock


def latency_summary(messages: pd.DataFrame, params: Params) -> pd.DataFrame:
    rows = []
    for key, part in messages.groupby(CONDITION, sort=False):
        for metric in ("latency_ms", "decision_ms"):
            values = stats.bootstrap_ci(part[metric].to_numpy(), seed=params.seed, key=(metric, *key), ci=params.ci,
                                        n_boot=params.n_boot, max_n=params.boot_max_n)
            enough = values["n"] >= params.min_n_p99
            if not enough:
                values["p99"] = values["p99_lo"] = values["p99_hi"] = np.nan
            rows.append({**dict(zip(CONDITION, key)), "metric": metric, "n_runs": part["run_id"].nunique(), **values,
                         "p99_status": "ok" if enough else f"suppressed_n_below_{params.min_n_p99}"})
    columns = [*CONDITION, "metric", "n_runs", "n", "mean", "mean_lo", "mean_hi", "p50", "p50_lo", "p50_hi", "p95", "p95_lo", "p95_hi",
               "p99", "p99_lo", "p99_hi", "p99_status", "ci_method"]
    return sort_frame(pd.DataFrame(rows, columns=columns), [*CONDITION, "metric"])


def run_units(ds: Dataset, messages: pd.DataFrame, params: Params) -> pd.DataFrame:
    grouped = {run_id: part["latency_ms"].to_numpy() for run_id, part in messages.groupby("run_id", sort=False)}
    rows = []
    for run in ds.included("latency"):
        if run.run_id not in grouped:
            continue
        values = stats.clean(grouped[run.run_id])
        p50, p95 = stats.percentiles(values, (0.5, 0.95))
        rows.append({"run_id": run.run_id, "arch": run.arch, "profile": run.profile, "devices": run.devices, "interval_s": run.interval_s,
                     "rep": run.rep, "n_messages": values.size, "run_p50_ms": p50, "run_p95_ms": p95,
                     "run_p95_status": "ok" if values.size >= params.min_n_run_p95 else f"low_n_below_{params.min_n_run_p95}"})
    columns = ["run_id", *CONDITION, "rep", "n_messages", "run_p50_ms", "run_p95_ms", "run_p95_status"]
    return sort_frame(pd.DataFrame(rows, columns=columns), [*CONDITION, "rep"])


def run_level_summary(units: pd.DataFrame, params: Params) -> pd.DataFrame:
    rows = []
    for key, part in units.groupby(CONDITION, sort=False):
        row: dict[str, Any] = {**dict(zip(CONDITION, key)), "n_runs": len(part), "min_messages_per_run": int(part["n_messages"].min()),
                               "median_messages_per_run": float(part["n_messages"].median())}
        for column in ("run_p50_ms", "run_p95_ms"):
            mean, low, high = stats.bootstrap_mean_ci(part[column], seed=params.seed, key=("run", column, *key), ci=params.ci, n_boot=params.n_boot)
            row.update({column: mean, f"{column}_lo": low, f"{column}_hi": high})
        rows.append(row)
    columns = [*CONDITION, "n_runs", "min_messages_per_run", "median_messages_per_run", "run_p50_ms", "run_p50_ms_lo", "run_p50_ms_hi",
               "run_p95_ms", "run_p95_ms_lo", "run_p95_ms_hi"]
    return sort_frame(pd.DataFrame(rows, columns=columns), CONDITION)


def _factor_order(factor: str, names: list[str]) -> list[str]:
    if factor == "arch":
        return [name for name in ARCHS if name in names]
    if factor == "profile":
        return [name for name in PROFILES if name in names]
    order = {f"{arch}:{profile}": (i, j) for i, arch in enumerate(ARCHS) for j, profile in enumerate(PROFILES)}
    return sorted(names, key=lambda name: order.get(name, (9, 9)))


def rank_tests(messages: pd.DataFrame, units: pd.DataFrame, params: Params) -> tuple[pd.DataFrame, pd.DataFrame]:
    kw_rows, dunn_rows = [], []
    frames = {"messages": messages.assign(arch_profile=messages["arch"] + ":" + messages["profile"]),
              "units": units.assign(arch_profile=units["arch"] + ":" + units["profile"])}
    for level, column, source in LEVELS:
        frame = frames[source]
        if frame.empty:
            continue
        for factor, strata in FAMILIES:
            for key, part in frame.groupby(strata, sort=False):
                labels = dict(zip(strata, key))
                stratum = ",".join(f"{name}={value:g}" if not isinstance(value, str) else f"{name}={value}" for name, value in labels.items())
                names = _factor_order(factor, sorted(part[factor].unique()))
                groups = {name: part.loc[part[factor] == name, column].to_numpy() for name in names}
                result = stats.kruskal(groups)
                sizes = [stats.clean(values).size for values in groups.values()]
                row = {"test": factor, "stratum": stratum, "arch": "", "profile": "", "devices": np.nan, "interval_s": np.nan, **labels, "level": level,
                       "k": result["k"], "n": result["n"], "min_group_n": min(sizes), "H": result["H"], "df": result["df"],
                       "p_asymptotic": result["p"], "p_exact": np.nan, "p_method": "asymptotic", "epsilon2": result["epsilon2"],
                       "magnitude": result["magnitude"]}
                if source == "units":
                    permutation = stats.kruskal_permutation(groups, seed=params.seed, key=(factor, stratum, level), exact_limit=params.perm_exact_limit,
                                                            monte_carlo=params.perm_monte_carlo)
                    row["p_exact"], row["p_method"] = permutation["p"], permutation["method"]
                basis = row["p_exact"] if source == "units" else row["p_asymptotic"]
                row["significant"] = bool(basis < params.alpha) if np.isfinite(basis) else False
                kw_rows.append(row)
                if result["k"] < 2:
                    continue
                for _, pair in stats.dunn(groups).iterrows():
                    delta = stats.cliffs_delta(groups[pair["group_a"]], groups[pair["group_b"]])
                    dunn_rows.append({"test": factor, "stratum": stratum, "arch": "", "profile": "", "devices": np.nan, "interval_s": np.nan, **labels, "level": level,
                                      **pair.to_dict(), "significant": bool(pair["p_adj"] < params.alpha), "cliffs_delta": delta,
                                      "cliffs_magnitude": stats.cliffs_label(delta)})
    kw_columns = ["test", "stratum", "arch", "profile", "devices", "interval_s", "level", "k", "n", "min_group_n", "H", "df", "p_asymptotic",
                  "p_exact", "p_method", "epsilon2", "magnitude", "significant"]
    dunn_columns = ["test", "stratum", "arch", "profile", "devices", "interval_s", "level", *stats.DUNN_COLUMNS, "significant", "cliffs_delta", "cliffs_magnitude"]
    return (sort_frame(pd.DataFrame(kw_rows, columns=kw_columns), SORT_TESTS[:6]),
            sort_frame(pd.DataFrame(dunn_rows, columns=dunn_columns), SORT_TESTS))


def counters_for_run(ds: Dataset, run: Run, group: str) -> dict[str, float]:
    metrics = ds.read(run, "service_metrics.csv", group)
    published = counter_values(metrics, "final", "vs_messages_published_total")
    processed = counter_values(metrics, "final", "decision_messages_total", "kind=sensor,result=ok")
    start = counter_values(metrics, "start", "decision_messages_total", "kind=sensor,result=ok")
    end = counter_values(metrics, "end", "decision_messages_total", "kind=sensor,result=ok")
    loss = max(0.0, 100.0 * (1 - processed / published)) if published > 0 and np.isfinite(processed) else np.nan
    return {"published": published, "processed": processed, "loss_pct": loss, "processed_per_s": (end - start) / run.window_s}


def scaling_runs(ds: Dataset, units: pd.DataFrame) -> pd.DataFrame:
    by_run = units.set_index("run_id") if not units.empty else units
    rows = []
    for run in ds.included("latency"):
        counters = counters_for_run(ds, run, GROUP)
        if not np.isfinite(counters["loss_pct"]):
            ds.issue(run, "warning", "no_loss_counters", "service_metrics.csv lacks the published or processed counter at the final moment")
        present = not by_run.empty and run.run_id in by_run.index
        rows.append({"run_id": run.run_id, "arch": run.arch, "profile": run.profile, "devices": run.devices, "interval_s": run.interval_s, "rep": run.rep,
                     **counters, "offered_per_s": run.devices / run.interval_s, "window_s": run.window_s,
                     "results_per_s": by_run.loc[run.run_id, "n_messages"] / run.window_s if present else np.nan,
                     "run_p50_ms": by_run.loc[run.run_id, "run_p50_ms"] if present else np.nan,
                     "run_p95_ms": by_run.loc[run.run_id, "run_p95_ms"] if present else np.nan})
    columns = ["run_id", *CONDITION, "rep", "published", "processed", "loss_pct", "processed_per_s", "offered_per_s", "window_s", "results_per_s", "run_p50_ms", "run_p95_ms"]
    return sort_frame(pd.DataFrame(rows, columns=columns), [*CONDITION, "rep"])


def scaling_summary(runs: pd.DataFrame, params: Params) -> pd.DataFrame:
    rows = []
    for key, part in runs.groupby(CONDITION, sort=False):
        row: dict[str, Any] = {**dict(zip(CONDITION, key)), "n_runs": len(part), "offered_per_s": float(part["offered_per_s"].iloc[0]),
                               "results_per_s": float(part["results_per_s"].mean())}
        for column in ("run_p95_ms", "loss_pct", "processed_per_s"):
            mean, low, high = stats.bootstrap_mean_ci(part[column], seed=params.seed, key=("scaling", column, *key), ci=params.ci, n_boot=params.n_boot)
            row.update({column: mean, f"{column}_lo": low, f"{column}_hi": high})
        rows.append(row)
    columns = [*CONDITION, "n_runs", "offered_per_s", "results_per_s", "run_p95_ms", "run_p95_ms_lo", "run_p95_ms_hi", "loss_pct", "loss_pct_lo", "loss_pct_hi",
               "processed_per_s", "processed_per_s_lo", "processed_per_s_hi"]
    return sort_frame(pd.DataFrame(rows, columns=columns), ["arch", "profile", "interval_s", "devices"])


def scaling_limits(summary: pd.DataFrame, limits: ScalabilityLimits) -> pd.DataFrame:
    rows = []
    for key, part in summary.groupby(["arch", "profile", "interval_s"], sort=False):
        row: dict[str, Any] = {"arch": key[0], "profile": key[1], "interval_s": key[2], "max_tested": int(part["devices"].max())}
        for item in limits.items:
            by_p95 = stats.first_exceeding(part["devices"], part["run_p95_ms"], item.p95_ms)
            by_loss = stats.first_exceeding(part["devices"], part["loss_pct"], item.loss_pct)
            limit = np.nanmin([by_p95, by_loss]) if np.isfinite([by_p95, by_loss]).any() else np.nan
            row.update({f"criterion_{item.name}": f"mean run p95 > {item.p95_ms:g} ms or loss > {item.loss_pct:g} %", f"limit_by_p95_{item.name}": by_p95, f"limit_by_loss_{item.name}": by_loss,
                        f"limit_devices_{item.name}": limit, f"result_{item.name}": "limit" if np.isfinite(limit) else "none up to max tested"})
        rows.append(row)
    columns = ["arch", "profile", "interval_s", "max_tested"] + [f"{prefix}_{item.name}" for item in limits.items for prefix in ("criterion", "limit_by_p95", "limit_by_loss", "limit_devices", "result")]
    return sort_frame(pd.DataFrame(rows, columns=columns), ["arch", "profile", "interval_s"])


def _profile_table(summary: pd.DataFrame, profile: str, params: Params) -> pd.DataFrame:
    latency = summary[(summary["metric"] == "latency_ms") & (summary["profile"] == profile)]
    reference = pick_reference(latency, ["devices", "interval_s"], [params.ref_devices, params.ref_interval_s], "n")
    return select(latency, ["devices", "interval_s"], reference)


def _latency_chart(profile: str, table: pd.DataFrame, params: Params) -> dict[str, Any]:
    profile_en, profile_tr = panel.PROFILE_LABELS[profile]
    condition = condition_text(table["devices"].iloc[0], table["interval_s"].iloc[0]) if not table.empty else "no data"
    chart_series = []
    for _, row in table.iterrows():
        points = [panel.point(name, row[name], row[f"{name}_lo"], row[f"{name}_hi"]) for name in ("p50", "p95", "p99")]
        chart_series.append(panel.series(row["arch"], panel.arch_label(row["arch"], f" (n={int(row['n'])})"), points))
    return panel.plot_chart(
        f"rq1_latency_{profile}", "bar", panel.text(f"End-to-end latency, {profile_en} profile", f"Uçtan uca gecikme, {profile_tr} profili"),
        f"latency_{profile}.csv", panel.axis("Percentile", "Yüzdelik", scale="category"), panel.axis("Latency", "Gecikme", "ms"), chart_series,
        note=panel.text(f"{condition}. n = messages. p99 is hidden below n={params.min_n_p99}. Message-level CI; interpret run-level tests.",
                        f"{condition}. n = mesaj sayısı. p99, n<{params.min_n_p99} ise gizlenir. Mesaj düzeyi GA; yorum koşu düzeyi testlerle."))


def _joined(items: list[ScalabilityLimit], lang: str) -> str:
    return ", ".join(item.label[lang] for item in items)


def _marker_limit(items: list[ScalabilityLimit]) -> str:
    names = [item.name for item in items]
    return PRIMARY_LIMIT if PRIMARY_LIMIT in names else names[0]


def _scaling_chart(identifier: str, column: str, measure: str, unit: str, summary: pd.DataFrame, table: pd.DataFrame, limits: ScalabilityLimits, interval: float | None,
                   title: dict[str, str], y_axis: dict[str, Any]) -> dict[str, Any]:
    chart_series, found = [], {}
    part = summary[summary["interval_s"] == interval] if interval is not None else summary.iloc[0:0]
    for profile in PROFILES:
        for arch in ARCHS:
            subset = part[(part["arch"] == arch) & (part["profile"] == profile)].sort_values("devices")
            if subset.empty:
                continue
            identifier_series = f"{arch}.{profile}"
            en, tr = panel.ARCH_LABELS[arch]
            profile_en, profile_tr = panel.PROFILE_LABELS[profile]
            chart_series.append(panel.series(identifier_series, panel.text(f"{en}, {profile_en}", f"{tr}, {profile_tr}"),
                                             [panel.point(row["devices"], row[column], row[f"{column}_lo"], row[f"{column}_hi"]) for _, row in subset.iterrows()]))
            limit = table[(table["arch"] == arch) & (table["profile"] == profile) & (table["interval_s"] == interval)]
            for item in limits.items if not limit.empty else ():
                value = limit[f"limit_by_{measure}_{item.name}"].iloc[0]
                if np.isfinite(value):
                    found.setdefault((identifier_series, panel.clean_number(value), f"{en}, {profile_en}", f"{tr}, {profile_tr}"), []).append(item)
    markers = [{"axis": "x", "value": value, "series": series, "limit": _marker_limit(items),
                "label": panel.text(f"{_joined(items, 'en')} limit {en}: N={value}", f"{_joined(items, 'tr')} sınır {tr}: N={value}")} for (series, value, en, tr), items in found.items()]
    thresholds: dict[float, list[ScalabilityLimit]] = {}
    for item in limits.items:
        thresholds.setdefault(item.p95_ms if measure == "p95" else item.loss_pct, []).append(item)
    for threshold, items in thresholds.items():
        markers.append({"axis": "y", "value": threshold, "limit": _marker_limit(items),
                        "label": panel.text(f"{_joined(items, 'en')}: threshold {threshold:g} {unit}", f"{_joined(items, 'tr')}: eşik {threshold:g} {unit}")})
    text_interval = f"{interval:g} s" if interval is not None else "no data"
    return panel.plot_chart(identifier, "line", title, "scaling.csv", panel.axis("Devices", "Cihaz sayısı", scale="log"), y_axis, chart_series, markers=markers,
                            note=panel.text(f"Interval {text_interval}. Mean over runs with bootstrap CI. Limit: smallest N over the threshold. Dotted lines: a threshold other than primary.",
                                            f"Aralık {text_interval}. Koşular üzerinden ortalama, bootstrap GA. Sınır: eşiği aşan en küçük N. Noktalı çizgiler: birincil dışındaki eşik."))


def _limits_table(table: pd.DataFrame, limits: ScalabilityLimits) -> dict[str, Any]:
    columns = [("arch", "Architecture", "Mimari"), ("profile", "Profile", "Profil"), ("interval_s", "Interval (s)", "Aralık (sn)")]
    for item in limits.items:
        criterion = f"{item.p95_ms:g} ms, {item.loss_pct:g} %"
        columns.append((f"limit_devices_{item.name}", f"Limit, {item.label['en']} ({criterion})", f"Sınır, {item.label['tr']} ({criterion})"))
    columns.append(("max_tested", "Largest tested", "Denenen en büyük"))
    return panel.table_chart("rq1_scaling_limits_table", panel.text("Scalability limit under each threshold", "Her eşikte ölçeklenebilirlik sınırı"), "scaling_limits.csv", table, columns,
                             note=panel.text("Smallest device count where mean run p95 or loss exceeds the threshold. A dash: no limit up to the largest tested count. The thresholds are assumptions.",
                                             "Ortalama koşu p95 veya kaybın eşiği aştığı en küçük cihaz sayısı. Çizgi: denenen en büyük sayıya kadar sınır yok. Eşikler varsayımdır."))


def analyse(ds: Dataset, params: Params, out: Output, limit_config: ScalabilityLimits) -> list[dict[str, Any]]:
    messages, clock = message_frame(ds, params)
    summary = latency_summary(messages, params)
    units = run_units(ds, messages, params)
    run_summary = run_level_summary(units, params)
    kw, dunn = rank_tests(messages, units, params)
    runs = scaling_runs(ds, units)
    scale = scaling_summary(runs, params)
    limits = scaling_limits(scale, limit_config)
    tables = (("latency_summary", summary, "Message-level latency per condition with n, bootstrap CI and p99 status"),
              ("latency_runs", units, "Run level: p50 and p95 of each run, the unit of interpretation"),
              ("latency_run_level", run_summary, "Run-level latency per condition with bootstrap CI over runs"),
              ("kruskal", kw, "Kruskal-Wallis at message and run level, epsilon squared, exact permutation p at run level"),
              ("dunn", dunn, "Dunn test with Holm adjustment and Cliff delta"),
              ("scaling_runs", runs, "Per run: published and processed readings at the final moment, loss, throughput, p95"),
              ("scaling", scale, "Latency, loss and throughput by device count"),
              ("scaling_limits", limits, "Scalability limit under each configured threshold, side by side: smallest device count over it"),
              ("clock_report", clock, "Negative durations per run: clipped within tolerance, or counted as clock errors and removed"))
    for name, frame, description in tables:
        out.table(RQ1, name, frame, group=GROUP, description=description)
    charts = []
    for profile in PROFILES:
        table = _profile_table(summary, profile, params)
        chart_rows = []
        for _, row in table.iterrows():
            for name in ("p50", "p95", "p99"):
                chart_rows.append({"arch": row["arch"], "devices": row["devices"], "interval_s": row["interval_s"], "percentile": name, "n": row["n"],
                                   "n_runs": row["n_runs"], "value_ms": row[name], "low_ms": row[f"{name}_lo"], "high_ms": row[f"{name}_hi"],
                                   "status": row["p99_status"] if name == "p99" else "ok"})
        out.table(RQ1, f"latency_{profile}", pd.DataFrame(chart_rows, columns=["arch", "devices", "interval_s", "percentile", "n", "n_runs", "value_ms", "low_ms", "high_ms", "status"]),
                  group=GROUP, description=f"Chart data, {profile} profile")
        charts.append(_latency_chart(profile, table, params))
    interval = None
    if not scale.empty:
        interval = params.ref_interval_s if (scale["interval_s"] == params.ref_interval_s).any() else float(scale["interval_s"].min())
    charts.append(_scaling_chart("rq1_scaling_p95", "run_p95_ms", "p95", "ms", scale, limits, limit_config, interval,
                                 panel.text("p95 latency by device count", "Cihaz sayısına göre p95 gecikme"), panel.axis("Mean run p95", "Ortalama koşu p95", "ms", "log")))
    charts.append(_scaling_chart("rq1_scaling_loss", "loss_pct", "loss", "%", scale, limits, limit_config, interval,
                                 panel.text("Message loss by device count", "Cihaz sayısına göre mesaj kaybı"), panel.axis("Loss", "Kayıp", "%")))
    charts.append(_limits_table(limits, limit_config))
    charts.append(panel.table_chart(
        "rq1_kruskal_table", panel.text("Kruskal-Wallis and epsilon squared, architecture factor", "Kruskal-Wallis ve epsilon kare, mimari etkeni"), "kruskal.csv", kw[kw["test"] == "arch"],
        (("stratum", "Stratum", "Tabaka"), ("level", "Level", "Düzey"), ("n", "n", "n"), ("H", "H", "H"), ("p_asymptotic", "p asymptotic", "p asimptotik"), ("p_exact", "p exact", "p kesin"),
         ("p_method", "Method", "Yöntem"), ("epsilon2", "ε²", "ε²"), ("magnitude", "Effect", "Etki")),
        note=panel.text("Run level is the basis of interpretation. With 3 repetitions the asymptotic p cannot go below about 0.027, the exact p reaches 0.004.",
                        "Yorumun esası koşu düzeyidir. 3 tekrarla asimptotik p yaklaşık 0,027'nin altına inemez, kesin p 0,004'e ulaşır.")))
    charts.append(panel.table_chart(
        "rq1_dunn_table", panel.text("Dunn test with Holm adjustment, architecture factor", "Holm düzeltmeli Dunn testi, mimari etkeni"), "dunn.csv", dunn[dunn["test"] == "arch"],
        (("stratum", "Stratum", "Tabaka"), ("level", "Level", "Düzey"), ("group_a", "A", "A"), ("group_b", "B", "B"), ("n_a", "n A", "n A"), ("n_b", "n B", "n B"), ("z", "z", "z"),
         ("p_adj", "p Holm", "p Holm"), ("significant", "Significant", "Anlamlı"), ("cliffs_delta", "Cliff δ", "Cliff δ")),
        note=panel.text("Dunn is asymptotic. With 3 runs per group its Holm p values stay large, so read it with the exact Kruskal-Wallis p and the effect size.",
                        "Dunn asimptotiktir. Grup başına 3 koşuyla Holm p değerleri büyük kalır; kesin Kruskal-Wallis p ve etki büyüklüğüyle okunmalıdır.")))
    return charts
