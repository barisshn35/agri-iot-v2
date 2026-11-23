import argparse
import collections
import csv
import json
import math
import os
import sys

ARCHES = ["edge", "fog", "cloud"]
PROFILES = ["good", "rural", "poor"]
COLORS = {"edge": "#2a78d6", "fog": "#eb6834", "cloud": "#1baf7a"}
LABELS_TR = {"edge": "Uç (Edge)", "fog": "Sis (Fog)", "cloud": "Bulut (Cloud)"}
PROFILE_TR = {"good": "İyi bağlantı", "rural": "Kırsal bağlantı", "poor": "Zayıf bağlantı"}


def pct(values, p):
    if not values:
        return float("nan")
    v = sorted(values)
    k = (len(v) - 1) * p
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return v[lo]
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def mean(values):
    return sum(values) / len(values) if values else float("nan")


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def service_deltas(rows):
    acc = collections.defaultdict(dict)
    for r in rows:
        acc[(r["vm"], r["metric"], r["labels"])][r["phase"]] = float(r["value"])
    out = collections.defaultdict(float)
    for (vm, metric, labels), ph in acc.items():
        if "end" in ph:
            out[(metric, labels)] += ph["end"] - ph.get("start", 0.0)
    return out


def classify(offered, processed, n_results, n_model, p50, early, late):
    if offered > 0 and processed / offered < 0.95:
        return "unstable"
    if n_results < 10 or n_model < 5:
        return "no_data"
    if p50 > 1000:
        return "unstable"
    if not math.isnan(early) and not math.isnan(late) and late > 2 * early + 100:
        return "unstable"
    return "stable"


def window_resources(rows, start, end):
    acc = collections.defaultdict(list)
    for r in rows:
        ts = float(r["ts"])
        if start <= ts <= end and r["value"] not in ("", "nan"):
            acc[(r["series"], r["vm"], r["service"])].append(float(r["value"]))
    return acc


def wan_bytes(rows):
    ph = collections.defaultdict(dict)
    for r in rows:
        ph[r["iface"]][r["phase"]] = (int(r["tx_bytes"]), int(r["rx_bytes"]))
    a = ph.get("wan-a", {})
    if "start" in a and "end" in a:
        return (a["end"][0] - a["start"][0]) + (a["end"][1] - a["start"][1])
    return float("nan")


def anomaly_quality(run_dir, start, end):
    labels = read_csv(os.path.join(run_dir, "labels.csv"))
    scored = read_csv(os.path.join(run_dir, "anomaly.csv"))
    labelled = {(r["device_id"], r["seq"]) for r in labels if start <= float(r["ts"]) <= end}
    n_scored = 0
    flagged = 0
    tp = 0
    lab_scored = 0
    for r in scored:
        ts = float(r["ts"])
        if not start <= ts <= end:
            continue
        n_scored += 1
        hit = r["is_anomaly"] == "True"
        flagged += hit
        if (r["device_id"], r["msg_id"].rsplit(".", 1)[1]) in labelled:
            lab_scored += 1
            tp += hit
    return {
        "labelled": len(labelled),
        "labelled_scored": lab_scored,
        "scored_in_window": n_scored,
        "flagged": flagged,
        "true_positive": tp,
        "recall": tp / lab_scored if lab_scored else float("nan"),
        "precision": tp / flagged if flagged else float("nan"),
        "flag_rate": flagged / n_scored if n_scored else float("nan"),
    }


def outage_metrics(run_dir, meta, results):
    o = meta.get("outage") or {}
    down = o.get("down_ts")
    up = o.get("up_ts")
    if down is None or up is None:
        return None
    w = meta["window"]
    c = meta["condition"]
    dur = max(up - down, 1e-9)
    act = sorted(float(r["t_actuator"]) for r in results)
    inside = [t for t in act if down <= t < up]
    marks = [down] + inside + [up]
    gap = max(b - a for a, b in zip(marks, marks[1:]))
    stale = [r for r in results if down <= float(r["t_sensor"]) < up and float(r["t_actuator"]) >= up]
    in_out = [r for r in results if down <= float(r["t_sensor"]) < up]
    lat_out = [float(r["latency_ms"]) for r in in_out]
    readings = read_csv(os.path.join(run_dir, "readings.csv"))
    expected = c["devices"] / c["interval_s"] * dur
    during = [r for r in readings if down <= float(r["ts"]) < up]
    delays = [float(r["rx_ts"]) - float(r["ts"]) for r in during]
    drain_end = max((float(r["rx_ts"]) for r in during), default=float("nan"))
    return {
        "down_ts": down,
        "up_ts": up,
        "measured_outage_s": dur,
        "actuations_during": len(inside),
        "actuations_per_min_during": len(inside) / dur * 60,
        "longest_actuation_gap_s": gap,
        "stale_commands": len(stale),
        "stale_latency_max_s": max((float(r["latency_ms"]) for r in stale), default=float("nan")) / 1000,
        "outage_results": len(in_out),
        "outage_latency_p50_ms": pct(lat_out, 0.5),
        "outage_latency_max_ms": max(lat_out) if lat_out else float("nan"),
        "readings_expected_during": expected,
        "readings_delivered_during": len(during),
        "readings_delivered_frac_raw": len(during) / expected if expected else float("nan"),
        "readings_delivered_frac": min(1.0, len(during) / expected) if expected else float("nan"),
        "reading_delay_max_s": max(delays) if delays else float("nan"),
        "reading_delay_p50_s": pct(delays, 0.5),
        "drain_after_up_s": max(0.0, drain_end - up) if not math.isnan(drain_end) else float("nan"),
        "model_active_during_outage": bool(meta.get("_model_onset_ts") is not None and meta["_model_onset_ts"] <= down),
        "readings_broker": ",".join(sorted({r["broker"] for r in readings})),
    }


def model_onset(run_dir):
    path = os.path.join(run_dir, "anomaly.csv")
    if not os.path.exists(path):
        return None
    best = None
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            t = float(r["ts"])
            if best is None or t < best:
                best = t
    return best


def analyse_run(run_dir):
    meta = json.load(open(os.path.join(run_dir, "meta.json")))
    c = meta["condition"]
    w = meta["window"]
    start, end, secs = w["start"], w["end"], w["seconds"]
    results = read_csv(os.path.join(run_dir, "results.csv"))
    in_win = sorted((r for r in results if start <= float(r["t_sensor"]) <= end), key=lambda r: float(r["t_sensor"]))
    onset = model_onset(run_dir)
    meta["_model_onset_ts"] = onset
    from_ts = max(start, onset) if onset is not None else float("inf")
    in_model = [r for r in in_win if float(r["t_sensor"]) >= from_ts]
    pre_model = [float(r["latency_ms"]) for r in in_win if float(r["t_sensor"]) < from_ts]
    all_lat = [float(r["latency_ms"]) for r in in_win]
    lat = [float(r["latency_ms"]) for r in in_model]
    dec = [float(r["decision_ms"]) for r in in_model]
    third = len(in_model) // 3
    early = pct(lat[:third], 0.5) if third else float("nan")
    late = pct(lat[-third:], 0.5) if third else float("nan")
    sd = service_deltas(read_csv(os.path.join(run_dir, "service_metrics.csv")))
    published = sd[("vs_messages_published_total", "")]
    processed = sd[("decision_messages_total", "kind=sensor,result=ok")]
    scored = sd[("decision_outputs_total", "kind=anomaly,outcome=sent")]
    dropped = sd[("decision_anomaly_dropped_total", "")]
    no_model = sd[("decision_messages_total", "kind=anomaly,result=no_model")]
    inf_n = sd[("decision_inference_seconds_count", "")]
    inf_s = sd[("decision_inference_seconds_sum", "")]
    offered = c["devices"] / c["interval_s"]
    p50 = pct(lat, 0.5)
    res = window_resources(read_csv(os.path.join(run_dir, "resources.csv")), start, end)
    dec_cpu = [v for (s, vm, svc), vals in res.items() if s == "container_cpu_cores" and svc == "decision" for v in vals]
    dec_mem = [v for (s, vm, svc), vals in res.items() if s == "container_memory_bytes" and svc == "decision" for v in vals]
    wan = wan_bytes(read_csv(os.path.join(run_dir, "router_counters.csv")))
    row = {
        "run_id": meta["run_id"],
        "experiment": c["experiment"],
        "arch": c["arch"],
        "profile": c["profile"],
        "devices": c["devices"],
        "interval_s": c["interval_s"],
        "outage_s": c["outage_s"],
        "store_forward": c["store_forward"],
        "rep": c["rep"],
        "status": meta["status"],
        "attempt": meta.get("attempt"),
        "window_start": start,
        "window_s": secs,
        "offered_msg_s": offered,
        "published_msg_s": published / secs,
        "processed_msg_s": processed / secs,
        "processed_ratio": processed / published if published else float("nan"),
        "results_in_window": len(in_win),
        "model_onset_s": onset - start if onset is not None else float("nan"),
        "latency_from_ts": from_ts if onset is not None else float("nan"),
        "results_model_active": len(in_model),
        "latency_p50_ms": p50,
        "latency_p95_ms": pct(lat, 0.95),
        "latency_p99_ms": pct(lat, 0.99),
        "latency_mean_ms": mean(lat),
        "latency_early_p50_ms": early,
        "latency_late_p50_ms": late,
        "latency_p50_pre_model_ms": pct(pre_model, 0.5),
        "latency_p50_all_window_ms": pct(all_lat, 0.5),
        "decision_p50_ms": pct(dec, 0.5),
        "decision_p95_ms": pct(dec, 0.95),
        "inference_mean_ms": inf_s / inf_n * 1000 if inf_n else float("nan"),
        "anomaly_scored": scored,
        "anomaly_dropped": dropped,
        "anomaly_no_model": no_model,
        "anomaly_coverage": scored / (scored + dropped) if scored + dropped else float("nan"),
        "decision_cpu_cores_mean": mean(dec_cpu),
        "decision_cpu_cores_p95": pct(dec_cpu, 0.95),
        "decision_mem_mb_mean": mean(dec_mem) / 1e6 if dec_mem else float("nan"),
        "wan_bytes": wan,
        "wan_kbit_s": wan * 8 / 1000 / secs if not math.isnan(wan) else float("nan"),
        "wan_bytes_per_reading": wan / published if published and not math.isnan(wan) else float("nan"),
        "ack_timeouts": meta.get("counters", {}).get("decision_ack_timeouts_total"),
        "sf_lost": meta.get("counters", {}).get("sf_lost_messages_total"),
        "sf_dropped": meta.get("counters", {}).get("sf_dropped_messages_total"),
        "clock_window": (meta.get("clock_window") or {}).get("status"),
    }
    row["regime"] = classify(offered, processed / secs, len(in_win), len(in_model), p50, early, late) if c["experiment"] == "latency" else ""
    row.update({"aq_" + k: v for k, v in anomaly_quality(run_dir, start, end).items()})
    om = outage_metrics(run_dir, meta, results) if c["experiment"] == "outage" else None
    vm_cpu = {vm: mean(vals) for (s, vm, svc), vals in res.items() if s == "vm_cpu_pct"}
    for vm, v in vm_cpu.items():
        row["vm_cpu_pct_" + vm] = v
    return row, om


def write_csv(path, rows):
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=keys)
        wr.writeheader()
        for r in rows:
            wr.writerow({k: ("" if isinstance(v, float) and math.isnan(v) else (round(v, 4) if isinstance(v, float) else v)) for k, v in r.items()})


def latest_attempts(rows, outs):
    best = {}
    for r, o in zip(rows, outs):
        key = r["run_id"]
        if key not in best or (r.get("attempt") or 0) > (best[key][0].get("attempt") or 0):
            best[key] = (r, o)
    return [v[0] for v in best.values()], [v[1] for v in best.values()]


def aggregate_latency(rows):
    groups = collections.defaultdict(list)
    for r in rows:
        if r["experiment"] == "latency" and r["status"] == "ok":
            groups[(r["arch"], r["profile"], r["devices"], r["interval_s"])].append(r)
    out = []
    for (arch, prof, n, i), rs in sorted(groups.items(), key=lambda kv: (ARCHES.index(kv[0][0]), PROFILES.index(kv[0][1]), kv[0][2] / kv[0][3])):
        st = [r for r in rs if r["regime"] == "stable"]
        out.append({
            "arch": arch,
            "profile": prof,
            "devices": n,
            "interval_s": i,
            "offered_msg_s": n / i,
            "reps_ok": len(rs),
            "reps_stable": len(st),
            "regime": "stable" if len(st) == len(rs) else ("mixed" if st else rs[0]["regime"]),
            "latency_p50_ms": pct([r["latency_p50_ms"] for r in st], 0.5),
            "latency_p50_min_ms": min((r["latency_p50_ms"] for r in st), default=float("nan")),
            "latency_p50_max_ms": max((r["latency_p50_ms"] for r in st), default=float("nan")),
            "latency_p95_ms": pct([r["latency_p95_ms"] for r in st], 0.5),
            "decision_p50_ms": pct([r["decision_p50_ms"] for r in st], 0.5),
            "processed_msg_s": pct([r["processed_msg_s"] for r in rs], 0.5),
            "processed_ratio": pct([r["processed_ratio"] for r in rs], 0.5),
            "anomaly_coverage": pct([r["anomaly_coverage"] for r in rs], 0.5),
            "inference_mean_ms": pct([r["inference_mean_ms"] for r in rs], 0.5),
            "decision_cpu_cores_mean": pct([r["decision_cpu_cores_mean"] for r in rs], 0.5),
            "wan_kbit_s": pct([r["wan_kbit_s"] for r in rs], 0.5),
            "wan_bytes_per_reading": pct([r["wan_bytes_per_reading"] for r in rs], 0.5),
        })
    return out


def capacity(agg):
    out = []
    for arch in ARCHES:
        for prof in PROFILES:
            rs = [a for a in agg if a["arch"] == arch and a["profile"] == prof]
            if not rs:
                continue
            stable = [a["offered_msg_s"] for a in rs if a["regime"] == "stable"]
            unstable = [a["offered_msg_s"] for a in rs if a["regime"] != "stable"]
            out.append({
                "arch": arch,
                "profile": prof,
                "max_stable_offered_msg_s": max(stable, default=0),
                "min_unstable_offered_msg_s": min(unstable, default=float("nan")),
                "max_processed_msg_s": max(a["processed_msg_s"] for a in rs),
                "conditions": len(rs),
            })
    return out


def figures(rows, agg, outs, fig_dir):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "font.size": 9,
        "axes.edgecolor": "#8a8984",
        "axes.labelcolor": "#0b0b0b",
        "axes.titlesize": 10,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.color": "#e6e5e1",
        "grid.linewidth": 0.6,
        "xtick.color": "#52514e",
        "ytick.color": "#52514e",
        "legend.frameon": False,
        "figure.dpi": 200,
        "savefig.bbox": "tight",
    })
    os.makedirs(fig_dir, exist_ok=True)
    made = []

    from matplotlib.lines import Line2D
    styles = {5.0: "-", 1.0: "--"}
    fig, axes = plt.subplots(1, 3, figsize=(10, 3.6), sharey=True)
    for ax, prof in zip(axes, PROFILES):
        for arch in ARCHES:
            for iv, ls in styles.items():
                pts = sorted([a for a in agg if a["arch"] == arch and a["profile"] == prof and a["interval_s"] == iv and a["regime"] == "stable"], key=lambda a: a["offered_msg_s"])
                if not pts:
                    continue
                x = [a["offered_msg_s"] for a in pts]
                y = [a["latency_p50_ms"] for a in pts]
                lo = [a["latency_p50_ms"] - a["latency_p50_min_ms"] for a in pts]
                hi = [a["latency_p50_max_ms"] - a["latency_p50_ms"] for a in pts]
                ax.errorbar(x, y, yerr=[lo, hi], color=COLORS[arch], ls=ls, marker="o" if iv == 5.0 else "s", ms=4.5, lw=1.6, capsize=2)
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_title(PROFILE_TR[prof])
        ax.set_xlabel("Sunulan yük (mesaj/sn)")
    axes[0].set_ylabel("Uçtan uca gecikme, medyan (ms)")
    handles = [Line2D([], [], color=COLORS[a], lw=1.6, label=LABELS_TR[a]) for a in ARCHES]
    handles += [Line2D([], [], color="#52514e", ls="-", marker="o", ms=4, label="5 sn aralık"), Line2D([], [], color="#52514e", ls="--", marker="s", ms=4, label="1 sn aralık")]
    fig.legend(handles=handles, loc="lower center", ncol=5, bbox_to_anchor=(0.5, -0.08))
    fig.suptitle("Kararlı bölgede aktüasyon gecikmesi, anomali modeli devredeyken (sensör → karar → aktüatör)", x=0.01, ha="left", fontsize=11)
    p = os.path.join(fig_dir, "fig_latency_stable.png")
    fig.savefig(p)
    plt.close(fig)
    made.append(p)

    fig, axes = plt.subplots(1, 3, figsize=(10, 3.6), sharey=True)
    for ax, prof in zip(axes, PROFILES):
        lim = 0
        for arch in ARCHES:
            byx = collections.defaultdict(list)
            for a in agg:
                if a["arch"] == arch and a["profile"] == prof:
                    byx[a["offered_msg_s"]].append(a)
            if not byx:
                continue
            xs = sorted(byx)
            ys = [pct([a["processed_msg_s"] for a in byx[x]], 0.5) for x in xs]
            lim = max(lim, max(xs))
            ax.plot(xs, ys, color=COLORS[arch], marker="o", ms=4.5, lw=1.6)
            for x, y in zip(xs, ys):
                if any(a["regime"] != "stable" for a in byx[x]):
                    ax.plot(x, y, marker="o", ms=7.5, mfc="white", mec=COLORS[arch], mew=1.5)
        if lim:
            ax.plot([1, lim], [1, lim], color="#8a8984", lw=0.8, ls=":")
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_title(PROFILE_TR[prof])
        ax.set_xlabel("Sunulan yük (mesaj/sn)")
    axes[0].set_ylabel("Karar servisinin işlediği (mesaj/sn)")
    handles = [Line2D([], [], color=COLORS[a], lw=1.6, marker="o", ms=4.5, label=LABELS_TR[a]) for a in ARCHES]
    handles += [Line2D([], [], color="#52514e", lw=0, marker="o", ms=7, mfc="white", mew=1.4, label="kararsız / doymuş"), Line2D([], [], color="#8a8984", ls=":", lw=0.8, label="işlenen = sunulan")]
    fig.legend(handles=handles, loc="lower center", ncol=5, bbox_to_anchor=(0.5, -0.08))
    fig.suptitle("Karar servisinin işleyebildiği yük ve doyma noktası", x=0.01, ha="left", fontsize=11)
    p = os.path.join(fig_dir, "fig_capacity.png")
    fig.savefig(p)
    plt.close(fig)
    made.append(p)

    fig, ax = plt.subplots(figsize=(5.6, 3.6))
    for arch in ARCHES:
        for iv, ls in styles.items():
            pts = collections.defaultdict(list)
            for a in agg:
                if a["arch"] == arch and a["interval_s"] == iv and not math.isnan(a["anomaly_coverage"]):
                    pts[a["offered_msg_s"]].append(a["anomaly_coverage"])
            xs = sorted(pts)
            if xs:
                ax.plot(xs, [100 * pct(pts[x], 0.5) for x in xs], color=COLORS[arch], ls=ls, marker="o" if iv == 5.0 else "s", ms=4.5, lw=1.6)
    ax.set_xscale("log")
    ax.set_ylim(0, 105)
    ax.set_xlabel("Sunulan yük (mesaj/sn)")
    ax.set_ylabel("Anomali puanlama kapsamı (%)")
    handles = [Line2D([], [], color=COLORS[a], lw=1.6, label=LABELS_TR[a]) for a in ARCHES]
    handles += [Line2D([], [], color="#52514e", ls="-", marker="o", ms=4, label="5 sn aralık"), Line2D([], [], color="#52514e", ls="--", marker="s", ms=4, label="1 sn aralık")]
    ax.legend(handles=handles, loc="lower left", fontsize=8)
    ax.set_title("Puanlanan / (puanlanan + düşürülen), üç profilin medyanı", loc="left")
    p = os.path.join(fig_dir, "fig_anomaly_coverage.png")
    fig.savefig(p)
    plt.close(fig)
    made.append(p)

    fig, ax = plt.subplots(figsize=(5.2, 3.4))
    pts = collections.defaultdict(list)
    for a in agg:
        if a["arch"] == "cloud" and not math.isnan(a["wan_kbit_s"]):
            pts[a["offered_msg_s"]].append(a["wan_kbit_s"])
    xs = sorted(pts)
    if xs:
        ax.plot(xs, [pct(pts[x], 0.5) for x in xs], color=COLORS["cloud"], marker="o", ms=4.5, lw=1.6)
    other = [a["wan_kbit_s"] for a in agg if a["arch"] != "cloud" and not math.isnan(a["wan_kbit_s"])]
    note = "Uç ve Sis: tüm koşullarda WAN trafiği {:.0f} kbit/sn".format(max(other)) if other else ""
    ax.text(0.02, 0.96, note, transform=ax.transAxes, va="top", fontsize=8, color="#52514e")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("Sunulan yük (mesaj/sn)")
    ax.set_ylabel("WAN trafiği (kbit/sn)")
    ax.set_title("Bulut mimarisinde sahadan buluta giden trafik", loc="left")
    p = os.path.join(fig_dir, "fig_wan_traffic.png")
    fig.savefig(p)
    plt.close(fig)
    made.append(p)

    orows = [(r, o) for r, o in zip(rows, outs) if o]
    if orows:
        durations = sorted({r["outage_s"] for r, _ in orows})
        fig, axes = plt.subplots(1, 2, figsize=(10, 3.6))
        width = 0.26
        for k, arch in enumerate(ARCHES):
            gaps = []
            fr = []
            for dd in durations:
                sel = [o for r, o in orows if r["arch"] == arch and r["outage_s"] == dd]
                gaps.append(pct([o["longest_actuation_gap_s"] for o in sel], 0.5) if sel else float("nan"))
                sf = [o for r, o in orows if r["arch"] == arch and r["outage_s"] == dd and not r["store_forward"]]
                fr.append(100 * pct([o["readings_delivered_frac"] for o in sf], 0.5) if sf else float("nan"))
            xs = [j + (k - 1) * width for j in range(len(durations))]
            axes[0].bar(xs, gaps, width * 0.9, color=COLORS[arch], label=LABELS_TR[arch])
            axes[1].bar(xs, fr, width * 0.9, color=COLORS[arch], label=LABELS_TR[arch])
            for x, g in zip(xs, gaps):
                if not math.isnan(g):
                    axes[0].text(x, g, f"{g:.0f}", ha="center", va="bottom", fontsize=7, color="#52514e")
        for ax in axes:
            ax.set_xticks(range(len(durations)))
            ax.set_xticklabels([f"{dd} sn" for dd in durations])
            ax.set_xlabel("WAN kesinti süresi")
            ax.grid(axis="x", visible=False)
        axes[0].set_ylabel("Aktüasyonsuz en uzun süre (sn)")
        axes[0].set_title("Kesinti sırasında sulama kontrolü", loc="left")
        axes[1].set_ylabel("Kesintide üretilen okumaların\nkarar noktasına ulaşan oranı (%)")
        axes[1].set_ylim(0, 110)
        axes[1].set_title("Store-and-forward kapalı", loc="left")
        axes[0].legend(loc="upper left")
        axes[1].text(0.0, -0.22, "Uç ve Sis: okumalar Fog broker'ında ölçüldü; bu mimarilerde ana kampanyada buluta veri gönderilmiyor.", transform=axes[1].transAxes, fontsize=7.5, color="#52514e")
        p = os.path.join(fig_dir, "fig_outage.png")
        fig.savefig(p)
        plt.close(fig)
        made.append(p)
    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("out_dir")
    ap.add_argument("--no-figures", action="store_true")
    a = ap.parse_args()
    runs = sorted(d for d in os.listdir(a.data_dir) if os.path.exists(os.path.join(a.data_dir, d, "meta.json")))
    rows, outs = [], []
    for d in runs:
        r, o = analyse_run(os.path.join(a.data_dir, d))
        rows.append(r)
        outs.append(o)
    rows, outs = latest_attempts(rows, outs)
    os.makedirs(a.out_dir, exist_ok=True)
    write_csv(os.path.join(a.out_dir, "runs.csv"), rows)
    write_csv(os.path.join(a.out_dir, "outage.csv"), [dict(run_id=r["run_id"], arch=r["arch"], outage_s=r["outage_s"], store_forward=r["store_forward"], rep=r["rep"], status=r["status"], model_onset_s=r["model_onset_s"], **o) for r, o in zip(rows, outs) if o])
    agg = aggregate_latency(rows)
    write_csv(os.path.join(a.out_dir, "latency_by_condition.csv"), agg)
    write_csv(os.path.join(a.out_dir, "capacity.csv"), capacity(agg))
    made = [] if a.no_figures else figures(rows, agg, outs, os.path.join(a.out_dir, "figures"))
    st = collections.Counter(r["status"] for r in rows)
    rg = collections.Counter(r["regime"] for r in rows if r["experiment"] == "latency" and r["status"] == "ok")
    print(f"runs {len(rows)} status {dict(st)} latency regimes {dict(rg)} figures {len(made)}")


if __name__ == "__main__":
    sys.exit(main())
