from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from . import field, panel, stats
from .common import counter_values, pick_reference, select, sort_frame
from .config import ARCHS, RQ2, Params, primary_broker
from .load import Dataset, Run
from .output import Output
from .rq1 import run_results

GROUP = "rq2_outage"
KEY = ["arch", "outage_s", "store_forward", "profile", "devices", "interval_s"]
MEANS = ("decisions_during_outage", "continuity_ratio", "lost_messages", "loss_pct", "recovery_s", "first_decision_after_up_s", "sf_drain_seconds")
RUN_COLUMNS = ["run_id", *KEY, "rep", "down_ts", "up_ts", "duration_s", "decisions_during_outage", "decisions_before", "continuity_ratio", "published", "reached_decision_side",
               "lost_messages", "loss_pct", "delivered_after_up", "recovery_s", "first_decision_after_up_s", "sf_lost_messages_total", "sf_dropped_messages_total", "sf_drain_seconds"]


def _outage_times(ds: Dataset, run: Run) -> tuple[float, float] | None:
    frame = ds.read(run, "outage.csv", GROUP)
    if frame is None or frame.empty:
        return None
    down = float(pd.to_numeric(frame["down_ts"], errors="coerce").iloc[0])
    up = float(pd.to_numeric(frame["up_ts"], errors="coerce").iloc[0])
    return (down, up) if np.isfinite(down) and np.isfinite(up) and up > down else None


def recovery_time(readings: pd.DataFrame, up: float) -> float:
    if readings.empty:
        return np.nan
    live = readings.loc[readings["ts"] >= up, "rx_ts"]
    replayed = readings.loc[(readings["ts"] < up) & (readings["rx_ts"] >= up), "rx_ts"]
    if live.empty:
        return np.nan
    end = float(live.min())
    if not replayed.empty:
        end = max(end, float(replayed.max()))
    return max(0.0, end - up)


def outage_row(ds: Dataset, run: Run, params: Params) -> dict[str, Any] | None:
    times = _outage_times(ds, run)
    if times is None:
        ds.issue(run, "error", "no_outage_times", "outage.csv is missing or has no down and up time")
        return None
    down, up = times
    results = run_results(ds, run, params, GROUP)
    readings = ds.read(run, "readings.csv", GROUP)
    metrics = ds.read(run, "service_metrics.csv", GROUP)
    row: dict[str, Any] = {"run_id": run.run_id, "arch": run.arch, "outage_s": run.outage_s, "store_forward": run.store_forward, "profile": run.profile, "devices": run.devices,
                           "interval_s": run.interval_s, "rep": run.rep, "down_ts": down, "up_ts": up, "duration_s": up - down}
    if results is not None:
        all_results = ds.read(run, "results.csv", GROUP)
        decisions = pd.to_numeric(all_results["t_decision"], errors="coerce")
        during = int(((decisions >= down) & (decisions <= up)).sum())
        before = int(((decisions >= run.window_start) & (decisions < down)).sum())
        after = decisions[decisions > up]
        expected = before / (down - run.window_start) * (up - down) if down > run.window_start else np.nan
        row.update(decisions_during_outage=during, decisions_before=before, continuity_ratio=during / expected if expected and expected > 0 else np.nan,
                   first_decision_after_up_s=float(after.min() - up) if not after.empty else np.nan)
    published = counter_values(metrics, "final", "vs_messages_published_total")
    row.update(published=published, sf_lost_messages_total=counter_values(metrics, "final", "sf_lost_messages_total"),
               sf_dropped_messages_total=counter_values(metrics, "final", "sf_dropped_messages_total"), sf_drain_seconds=counter_values(metrics, "final", "sf_drain_seconds"))
    if readings is not None:
        reached = readings[readings["broker"] == primary_broker(run.arch)]
        reached = reached.assign(ts=pd.to_numeric(reached["ts"], errors="coerce"), rx_ts=pd.to_numeric(reached["rx_ts"], errors="coerce"))
        lost = max(0.0, published - len(reached)) if np.isfinite(published) else np.nan
        row.update(reached_decision_side=len(reached), lost_messages=lost, loss_pct=100.0 * lost / published if published > 0 else np.nan,
                   delivered_after_up=int(((reached["ts"] < up) & (reached["rx_ts"] >= up)).sum()), recovery_s=recovery_time(reached, up))
    return row


def outage_tables(ds: Dataset, params: Params) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = [row for row in (outage_row(ds, run, params) for run in ds.included("outage")) if row is not None]
    runs = sort_frame(pd.DataFrame(rows, columns=RUN_COLUMNS), [*KEY, "rep"])
    aggregated = []
    for key, part in runs.groupby(KEY, sort=False):
        row: dict[str, Any] = {**dict(zip(KEY, key)), "n_runs": len(part)}
        for column in MEANS:
            mean, low, high = stats.bootstrap_mean_ci(part[column], seed=params.seed, key=("outage", column, *key), ci=params.ci, n_boot=params.n_boot)
            row.update({column: mean, f"{column}_lo": low, f"{column}_hi": high})
        row["recovery_n"] = int(part["recovery_s"].notna().sum())
        aggregated.append(row)
    columns = [*KEY, "n_runs", "recovery_n"] + [f"{name}{suffix}" for name in MEANS for suffix in ("", "_lo", "_hi")]
    return runs, sort_frame(pd.DataFrame(aggregated, columns=columns), KEY)


def _chart(identifier: str, column: str, summary: pd.DataFrame, reference: tuple[Any, ...] | None, title: dict[str, str], y_axis: dict[str, Any]) -> dict[str, Any]:
    part = select(summary, ["profile", "devices", "interval_s"], reference)
    chart_series = []
    for arch in ARCHS:
        for enabled in (True, False):
            subset = part[(part["arch"] == arch) & (part["store_forward"] == enabled)].sort_values("outage_s")
            if subset.empty:
                continue
            sf = panel.sf_label(enabled)
            name = panel.arch_label(arch)
            chart_series.append(panel.series(f"{arch}.{'sf_on' if enabled else 'sf_off'}", panel.text(f"{name['en']}, {sf['en']}", f"{name['tr']}, {sf['tr']}"),
                                             [panel.point(f"{row['outage_s']:g} s", row[column], row[f"{column}_lo"], row[f"{column}_hi"]) for _, row in subset.iterrows()]))
    condition = f"{reference[0]}, N={int(reference[1])}, {float(reference[2]):g} s" if reference else "no data"
    return panel.plot_chart(identifier, "bar", title, "outage.csv", panel.axis("Outage length", "Kesinti süresi", scale="category"), y_axis, chart_series,
                            note=panel.text(f"{condition}. Mean over runs with bootstrap CI.", f"{condition}. Koşular üzerinden ortalama, bootstrap GA."))


def analyse(ds: Dataset, params: Params, out: Output) -> list[dict[str, Any]]:
    runs, summary = outage_tables(ds, params)
    out.table(RQ2, "outage_runs", runs, group=GROUP, description="Per outage run: decisions during the outage, lost messages, recovery time")
    out.table(RQ2, "outage", summary, group=GROUP, description="Outage length by store-and-forward: means over runs with bootstrap CI")
    reference = pick_reference(summary, ["profile", "devices", "interval_s"], [params.ref_profile, params.ref_devices, params.ref_interval_s], "n_runs")
    charts = [
        _chart("rq2_decisions_during_outage", "decisions_during_outage", summary, reference, panel.text("Decisions during the outage", "Kesinti sırasında verilen kararlar"), panel.axis("Decisions", "Karar", "count")),
        _chart("rq2_lost_messages", "lost_messages", summary, reference, panel.text("Lost messages", "Kayıp mesajlar"), panel.axis("Readings that never reached the decision side", "Karar tarafına ulaşmayan okumalar", "count")),
        _chart("rq2_recovery_time", "recovery_s", summary, reference, panel.text("Recovery time after the link returns", "Bağlantı dönünce toparlanma süresi"), panel.axis("Recovery", "Toparlanma", "s")),
    ]
    f2_runs, f2_table = field.f2_tables(ds, params)
    out.table(RQ2, "field_f2_runs", f2_runs, group=field.GROUP_F2, description="Field F2, per run: decisions, pump state, data loss, detection, recovery and link outages. " + field.OUTAGE_NOTE)
    out.table(RQ2, "field_f2", f2_table, group=field.GROUP_F2, description="Field F2: fault by architecture, physical system only")
    for (label, profile), variant in ds.hub_variants("f2").items():
        name = field.variant_name(label, profile)
        variant_runs, variant_table = field.f2_tables(ds, params, variant)
        out.table(RQ2, f"field_f2_{name}_runs", variant_runs, group=field.GROUP_F2, description=f"Field F2 with hub_label {label}, hub_profile {profile}: kept apart from the main campaign. " + field.OUTAGE_NOTE)
        out.table(RQ2, f"field_f2_{name}", variant_table, group=field.GROUP_F2, description=f"Field F2 with hub_label {label}, hub_profile {profile}, by fault and architecture")
    charts.append(field.f2_chart(f2_table))
    return charts
