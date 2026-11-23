import argparse
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.patches import Patch

COLORS = {"edge": "#2a78d6", "fog": "#eb6834", "cloud": "#1baf7a"}
LABELS = {"edge": "Uç (Edge) + senkron", "fog": "Sis (Fog) + senkron", "cloud": "Bulut (Cloud)"}


def style():
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": "#8a8984", "axes.titlesize": 10,
        "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": "#e6e5e1",
        "grid.linewidth": 0.6, "xtick.color": "#52514e", "ytick.color": "#52514e", "legend.frameon": False,
        "figure.dpi": 200, "savefig.bbox": "tight",
    })


def wan_figure(out):
    g = pd.read_csv(os.path.join(out, "sync_traffic_by_condition.csv"))
    loads = [(100, 5.0, "20 mesaj/sn\n(5 sn aralık)"), (50, 1.0, "50 mesaj/sn\n(1 sn aralık)"), (500, 5.0, "100 mesaj/sn\n(5 sn aralık)")]
    fig, ax = plt.subplots(figsize=(7.2, 3.8))
    w = 0.26
    for k, arch in enumerate(["cloud", "edge", "fog"]):
        ys, lo, hi = [], [], []
        for n, i, _ in loads:
            sel = g[(g.devices == n) & (g.interval_s == i)]
            col = "cloud_wan_kbit_s" if arch == "cloud" else "wan_kbit_s"
            v = sel[col] if arch == "cloud" else sel[sel.arch == arch][col]
            v = v.drop_duplicates() if arch == "cloud" else v
            ys.append(v.median()); lo.append(v.median() - v.min()); hi.append(v.max() - v.median())
        xs = np.arange(len(loads)) + (k - 1) * w
        ax.bar(xs, ys, w * 0.92, color=COLORS[arch], label=LABELS[arch], yerr=[lo, hi], capsize=2, error_kw={"elinewidth": 0.8, "ecolor": "#52514e"})
        for x, y in zip(xs, ys):
            ax.text(x, y + 6, f"{y:.0f}", ha="center", va="bottom", fontsize=7, color="#52514e")
    ax.set_xticks(range(len(loads)))
    ax.set_xticklabels([l for _, _, l in loads])
    ax.grid(axis="x", visible=False)
    ax.set_ylabel("WAN trafiği (kbit/sn)")
    ax.set_title("Sahadan buluta giden trafik: ham okumalar (Cloud) ve olay + özet senkronu (Edge/Fog)", loc="left")
    ax.legend(loc="upper left")
    ax.text(0.0, -0.25, "Çubuk: üç ağ profilinin medyanı; çizgi: profiller arası aralık. 1 sn aralıkta anomali işaretleme oranı %36–51 olduğu için olay trafiği yükseliyor.", transform=ax.transAxes, fontsize=7.5, color="#52514e")
    p = os.path.join(out, "figures", "fig_sync_wan.png")
    fig.savefig(p)
    plt.close(fig)
    return p


def outage_figure(out):
    o = pd.read_csv(os.path.join(out, "sync_outage_runs.csv"))
    durs = sorted(o.outage_s.unique())
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    w = 0.2
    combos = [("edge", True), ("edge", False), ("fog", True), ("fog", False)]
    for k, (arch, sf) in enumerate(combos):
        ys = [100 * o[(o.arch == arch) & (o.outage_s == d) & (o.store_forward == sf)].results_synced_frac.median() for d in durs]
        xs = np.arange(len(durs)) + (k - 1.5) * w
        ax.bar(xs, ys, w * 0.92, color=COLORS[arch], alpha=1.0 if sf else 0.45, hatch=None if sf else "///", edgecolor="white", linewidth=0.6)
        for x, y in zip(xs, ys):
            ax.text(x, y + 1.5, f"{y:.0f}", ha="center", va="bottom", fontsize=7, color="#52514e")
    ax.set_xticks(range(len(durs)))
    ax.set_xticklabels([f"{d} sn" for d in durs])
    ax.set_xlabel("WAN kesinti süresi")
    ax.set_ylim(0, 128)
    ax.set_yticks(range(0, 101, 20))
    ax.grid(axis="x", visible=False)
    ax.set_ylabel("Kesintide üretilen aktüasyon olaylarının\nbuluta ulaşan oranı (%)")
    ax.set_title("Kesinti sırasında buluta senkron: store-and-forward açık ve kapalı", loc="left")
    handles = [Patch(color=COLORS["edge"], label="Uç (Edge)"), Patch(color=COLORS["fog"], label="Sis (Fog)"),
               Patch(facecolor="#8a8984", label="SF açık"), Patch(facecolor="#8a8984", alpha=0.45, hatch="///", edgecolor="white", label="SF kapalı")]
    ax.legend(handles=handles, loc="upper center", ncol=4, fontsize=8)
    p = os.path.join(out, "figures", "fig_sync_outage.png")
    fig.savefig(p)
    plt.close(fig)
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sync_out")
    a = ap.parse_args()
    style()
    os.makedirs(os.path.join(a.sync_out, "figures"), exist_ok=True)
    print(wan_figure(a.sync_out), outage_figure(a.sync_out))


if __name__ == "__main__":
    main()
