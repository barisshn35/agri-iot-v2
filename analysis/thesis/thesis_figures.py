import argparse
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

ARCHES = ["edge", "fog", "cloud"]
PROFILES = ["good", "rural", "poor"]
COLORS = {"edge": "#2a78d6", "fog": "#eb6834", "cloud": "#1baf7a"}
NAMES = {"edge": "Edge", "fog": "Fog", "cloud": "Cloud"}
LOADS = [2, 10, 50, 200, 1000]


def style():
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 8.5, "axes.edgecolor": "#8a8984", "axes.titlesize": 9.5,
        "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": "#e6e5e1",
        "grid.linewidth": 0.6, "xtick.color": "#52514e", "ytick.color": "#52514e", "legend.frameon": False,
        "figure.dpi": 220, "savefig.bbox": "tight",
    })


def load_axis(ax):
    ax.set_xscale("log")
    ax.set_xticks(LOADS)
    ax.set_xticklabels([str(x) for x in LOADS])
    ax.minorticks_off()
    ax.set_xlabel("Offered load (messages/s)")


def fig_latency(runs, out):
    lat = runs[(runs.experiment == "latency") & (runs.regime == "stable")]
    fig, axes = plt.subplots(1, 3, figsize=(7.4, 2.9), sharey=True)
    for ax, prof in zip(axes, PROFILES):
        for arch in ARCHES:
            for i, ls, mk, fc in [(5.0, "-", "o", None), (1.0, ":", "s", "white")]:
                g = lat[(lat.arch == arch) & (lat.profile == prof) & (lat.interval_s == i)]
                s = g.groupby("offered_msg_s").latency_p50_ms.agg(["median", "min", "max"]).reset_index()
                if s.empty:
                    continue
                ax.errorbar(s.offered_msg_s, s["median"], yerr=[s["median"] - s["min"], s["max"] - s["median"]],
                            color=COLORS[arch], ls=ls, marker=mk, ms=3.6, lw=1.3 if i == 5 else 1.0,
                            mfc=fc if fc else COLORS[arch], mec=COLORS[arch], capsize=1.5, elinewidth=0.7)
        ax.set_yscale("log")
        load_axis(ax)
        ax.set_title(f"{prof} profile", loc="left")
    axes[0].set_ylabel("Median actuation latency (ms)")
    h = [Line2D([], [], color=COLORS[a], lw=1.6, label=NAMES[a]) for a in ARCHES]
    h += [Line2D([], [], color="#52514e", marker="o", ls="-", ms=3.6, label="5 s interval"),
          Line2D([], [], color="#52514e", marker="s", ls=":", ms=3.6, mfc="white", label="1 s interval")]
    fig.legend(handles=h, loc="lower center", ncol=5, bbox_to_anchor=(0.5, -0.06))
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    p = os.path.join(out, "fig4_latency.png"); fig.savefig(p); plt.close(fig); return p


def fig_scalability(cond, out):
    fig, axes = plt.subplots(1, 3, figsize=(7.4, 2.9), sharey=True)
    for ax, prof in zip(axes, PROFILES):
        for arch in ARCHES:
            for i, ls in [(5.0, "-"), (1.0, ":")]:
                g = cond[(cond.arch == arch) & (cond.profile == prof) & (cond.interval_s == i)].sort_values("offered_msg_s")
                g = g[g.p95.notna()]
                ax.plot(g.offered_msg_s, g.p95, color=COLORS[arch], ls=ls, lw=1.3 if i == 5 else 1.0)
                ok = g[g.loss <= 0.01]
                bad = g[g.loss > 0.01]
                ax.scatter(ok.offered_msg_s, ok.p95, s=12, color=COLORS[arch], marker="o" if i == 5 else "s",
                           facecolors=COLORS[arch] if i == 5 else "white", zorder=3)
                ax.scatter(bad.offered_msg_s, bad.p95, s=22, color=COLORS[arch], marker="x", zorder=3, linewidths=1.2)
        for thr in (500, 1000):
            ax.axhline(thr, color="#8a8984", lw=0.8, ls="--")
        ax.text(1.8, 560, "500 ms", fontsize=7, color="#52514e")
        ax.text(1.8, 1120, "1,000 ms", fontsize=7, color="#52514e")
        ax.set_yscale("log")
        load_axis(ax)
        ax.set_title(f"{prof} profile", loc="left")
    axes[0].set_ylabel("p95 actuation latency (ms)")
    h = [Line2D([], [], color=COLORS[a], lw=1.6, label=NAMES[a]) for a in ARCHES]
    h += [Line2D([], [], color="#52514e", ls="-", label="5 s interval"), Line2D([], [], color="#52514e", ls=":", label="1 s interval"),
          Line2D([], [], color="#52514e", marker="x", ls="none", label="loss > 1%")]
    fig.legend(handles=h, loc="lower center", ncol=6, bbox_to_anchor=(0.5, -0.06))
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    p = os.path.join(out, "fig5_scalability.png"); fig.savefig(p); plt.close(fig); return p


def fig_outage(full_out, sync_out, out):
    o = pd.read_csv(os.path.join(full_out, "outage.csv"))
    so = pd.read_csv(os.path.join(sync_out, "sync_outage_runs.csv"))
    durs = [30, 120, 600]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(7.4, 3.0), gridspec_kw={"width_ratios": [1, 1.35]})
    w = 0.26
    for k, arch in enumerate(ARCHES):
        g = o[o.arch == arch]
        med = [g[g.outage_s == d].longest_actuation_gap_s.median() for d in durs]
        lo = [m - g[g.outage_s == d].longest_actuation_gap_s.min() for m, d in zip(med, durs)]
        hi = [g[g.outage_s == d].longest_actuation_gap_s.max() - m for m, d in zip(med, durs)]
        xs = np.arange(3) + (k - 1) * w
        a1.bar(xs, med, w * 0.92, color=COLORS[arch], yerr=[lo, hi], capsize=1.5, error_kw={"elinewidth": 0.7, "ecolor": "#52514e"}, label=NAMES[arch])
        for x, m in zip(xs, med):
            a1.text(x, m + 12, f"{m:.0f}", ha="center", fontsize=6.5, color="#52514e")
    a1.set_xticks(range(3)); a1.set_xticklabels([f"{d} s" for d in durs]); a1.grid(axis="x", visible=False)
    a1.set_xlabel("Outage duration"); a1.set_ylabel("Longest interval without actuation (s)")
    a1.set_title("(a) Irrigation control during the outage", loc="left")
    a1.legend(loc="upper left", fontsize=7.5)
    combos = [("cloud", False), ("cloud", True), ("edge", False), ("edge", True), ("fog", False), ("fog", True)]
    w2 = 0.135
    for k, (arch, sf) in enumerate(combos):
        if arch == "cloud":
            g = o[(o.arch == "cloud") & (o.store_forward == sf)]
            ys = [100 * g[g.outage_s == d].readings_delivered_frac.median() for d in durs]
        else:
            g = so[(so.arch == arch) & (so.store_forward == sf)]
            ys = [100 * g[g.outage_s == d].results_synced_frac.median() for d in durs]
        xs = np.arange(3) + (k - 2.5) * w2
        a2.bar(xs, ys, w2 * 0.92, color=COLORS[arch], alpha=1.0 if sf else 0.45, hatch=None if sf else "////", edgecolor="white", linewidth=0.5)
    a2.set_xticks(range(3)); a2.set_xticklabels([f"{d} s" for d in durs]); a2.grid(axis="x", visible=False)
    a2.set_ylim(0, 125); a2.set_yticks(range(0, 101, 20))
    a2.set_xlabel("Outage duration"); a2.set_ylabel("Data from the outage that\nreached the cloud (%)")
    a2.set_title("(b) Data reaching the cloud", loc="left")
    hs = [Patch(color=COLORS[a], label=NAMES[a]) for a in ARCHES] + [Patch(facecolor="#8a8984", label="SF on"),
          Patch(facecolor="#8a8984", alpha=0.45, hatch="////", edgecolor="white", label="SF off")]
    a2.legend(handles=hs, loc="upper center", ncol=5, fontsize=7, columnspacing=0.8, handlelength=1.2)
    fig.tight_layout()
    p = os.path.join(out, "fig6_outage.png"); fig.savefig(p); plt.close(fig); return p


def fig_wan(sync_out, out):
    g = pd.read_csv(os.path.join(sync_out, "sync_traffic_by_condition.csv"))
    loads = [(100, 5.0, "20 messages/s\n(5 s interval)"), (50, 1.0, "50 messages/s\n(1 s interval)"), (500, 5.0, "100 messages/s\n(5 s interval)")]
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    w = 0.26
    for k, arch in enumerate(["cloud", "edge", "fog"]):
        ys, lo, hi = [], [], []
        for n, i, _ in loads:
            sel = g[(g.devices == n) & (g.interval_s == i)]
            v = sel.drop_duplicates("profile").cloud_wan_kbit_s if arch == "cloud" else sel[sel.arch == arch].wan_kbit_s
            ys.append(v.median()); lo.append(v.median() - v.min()); hi.append(v.max() - v.median())
        xs = np.arange(3) + (k - 1) * w
        lab = {"cloud": "Cloud (raw readings)", "edge": "Edge (events and summaries)", "fog": "Fog (events and summaries)"}[arch]
        ax.bar(xs, ys, w * 0.92, color=COLORS[arch], label=lab, yerr=[lo, hi], capsize=1.5, error_kw={"elinewidth": 0.7, "ecolor": "#52514e"})
        for x, y in zip(xs, ys):
            ax.text(x, y + 8, f"{y:.0f}", ha="center", fontsize=6.5, color="#52514e")
    ax.set_xticks(range(3)); ax.set_xticklabels([l for _, _, l in loads]); ax.grid(axis="x", visible=False)
    ax.set_ylabel("WAN traffic (kbit/s)")
    ax.legend(loc="upper left", fontsize=7.5)
    fig.tight_layout()
    p = os.path.join(out, "fig7_wan.png"); fig.savefig(p); plt.close(fig); return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("full_out")
    ap.add_argument("sync_out")
    ap.add_argument("thesis_out")
    a = ap.parse_args()
    style()
    out = os.path.join(a.thesis_out, "figures")
    os.makedirs(out, exist_ok=True)
    runs = pd.read_csv(os.path.join(a.full_out, "runs.csv"))
    cond = pd.read_csv(os.path.join(a.thesis_out, "conditions.csv"))
    for p in (fig_latency(runs, out), fig_scalability(cond, out), fig_outage(a.full_out, a.sync_out, out), fig_wan(a.sync_out, out)):
        print(p)


if __name__ == "__main__":
    main()
