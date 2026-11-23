import argparse
import itertools
import json
import math
import os

import numpy as np
import pandas as pd
from scipy import stats

ARCHES = ["edge", "fog", "cloud"]
PROFILES = ["good", "rural", "poor"]
VCPU = {"cloud": 4, "fog": 2, "edge1": 1, "edge2": 1}
IDLE_W, FULL_W = 3.0, 9.0


def kw_exact(groups):
    allv = np.concatenate(groups)
    sizes = [len(g) for g in groups]
    h_obs = stats.kruskal(*groups).statistic
    idx = list(range(len(allv)))
    count = total = 0
    def parts(rem, sizes):
        if len(sizes) == 1:
            yield [list(rem)]
            return
        for c in itertools.combinations(rem, sizes[0]):
            rest = [x for x in rem if x not in c]
            for p in parts(rest, sizes[1:]):
                yield [list(c)] + p
    for p in parts(idx, sizes):
        h = stats.kruskal(*[allv[q] for q in p]).statistic
        total += 1
        if h >= h_obs - 1e-12:
            count += 1
    return count / total


def dunn(groups):
    allv = np.concatenate(groups)
    n = len(allv)
    ranks = stats.rankdata(allv)
    _, counts = np.unique(allv, return_counts=True)
    tie = np.sum(counts ** 3 - counts) / (12 * (n - 1))
    s2 = n * (n + 1) / 12 - tie
    out, start = [], 0
    mr = []
    for g in groups:
        mr.append(ranks[start:start + len(g)].mean())
        start += len(g)
    res = {}
    for i, j in itertools.combinations(range(len(groups)), 2):
        se = math.sqrt(s2 * (1 / len(groups[i]) + 1 / len(groups[j])))
        z = (mr[i] - mr[j]) / se if se else 0.0
        res[(i, j)] = 2 * stats.norm.sf(abs(z))
    return res


def holm(ps):
    keys = sorted(ps, key=ps.get)
    m = len(keys)
    out, run = {}, 0.0
    for r, k in enumerate(keys):
        run = max(run, min(1.0, (m - r) * ps[k]))
        out[k] = run
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("full_data")
    ap.add_argument("full_out")
    ap.add_argument("out")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    runs = pd.read_csv(os.path.join(a.full_out, "runs.csv"))
    lat = runs[runs.experiment == "latency"].copy()
    lat["loss"] = (1 - lat.processed_ratio).clip(lower=0)

    tests = []
    for prof in PROFILES:
        for (n, i), g in lat[lat.profile == prof].groupby(["devices", "interval_s"]):
            st = g[g.regime == "stable"]
            for metric in ["latency_p50_ms", "latency_p95_ms"]:
                groups, names = [], []
                for arch in ARCHES:
                    v = st[st.arch == arch][metric].dropna().to_numpy()
                    if len(v) >= 2:
                        groups.append(v); names.append(arch)
                if len(groups) < 2:
                    continue
                kw = stats.kruskal(*groups)
                nn = sum(len(x) for x in groups)
                d = dunn(groups)
                row = {"profile": prof, "devices": n, "interval_s": i, "offered_msg_s": n / i, "metric": metric,
                       "groups": "+".join(names), "n": nn, "H": kw.statistic, "p_chi2": kw.pvalue,
                       "p_exact": kw_exact(groups), "epsilon2": kw.statistic / (nn - 1)}
                adj = holm(d)
                for (x, y), p in d.items():
                    row[f"dunn_{names[x]}_{names[y]}"] = p
                    row[f"dunn_{names[x]}_{names[y]}_holm"] = adj[(x, y)]
                    gx, gy = groups[x], groups[y]
                    row[f"sep_{names[x]}_{names[y]}"] = "<" if gx.max() < gy.min() else (">" if gx.min() > gy.max() else "overlap")
                tests.append(row)
    t = pd.DataFrame(tests)
    t.to_csv(os.path.join(a.out, "runlevel_tests.csv"), index=False)

    cond = lat.groupby(["arch", "profile", "devices", "interval_s", "offered_msg_s"]).agg(
        reps=("run_id", "size"), stable=("regime", lambda s: (s == "stable").sum()),
        p50=("latency_p50_ms", "median"), p95=("latency_p95_ms", "median"), p99=("latency_p99_ms", "median"),
        dec_p50=("decision_p50_ms", "median"), loss=("loss", "median"), loss_max=("loss", "max"),
        throughput=("processed_msg_s", "median"), coverage=("anomaly_coverage", "median"),
        cpu=("decision_cpu_cores_mean", "median"), mem=("decision_mem_mb_mean", "median"),
        inference=("inference_mean_ms", "median")).reset_index()
    cond.to_csv(os.path.join(a.out, "conditions.csv"), index=False)

    lim = []
    for (arch, prof, i), g in cond.groupby(["arch", "profile", "interval_s"]):
        g = g.sort_values("devices")
        for thr in (500, 1000):
            bad = g[(g.p95.isna()) | (g.p95 > thr) | (g.loss > 0.01)]
            first = int(bad.devices.min()) if len(bad) else None
            last_ok = g[g.devices < first].devices.max() if first else g.devices.max()
            lim.append({"arch": arch, "profile": prof, "interval_s": i, "p95_threshold_ms": thr,
                        "limit_devices": first, "limit_msg_s": first / i if first else None,
                        "largest_ok_devices": last_ok, "largest_ok_msg_s": last_ok / i if last_ok == last_ok else None})
    pd.DataFrame(lim).to_csv(os.path.join(a.out, "scalability_limits.csv"), index=False)

    clock = []
    for rid in runs.run_id:
        m = json.load(open(os.path.join(a.full_data, rid, "meta.json")))
        cw = m.get("clock_window") or {}
        for vm, v in (cw.get("vms") or {}).items():
            clock.append({"run_id": rid, "vm": vm, "on_path": v.get("on_path"), "max_abs_offset_ms": v.get("max_abs_offset_ms")})
    c = pd.DataFrame(clock)
    c.to_csv(os.path.join(a.out, "clock_offsets.csv"), index=False)
    cs = c.groupby("vm").max_abs_offset_ms.describe(percentiles=[0.5, 0.95, 0.99])
    cs.to_csv(os.path.join(a.out, "clock_offsets_summary.csv"))

    energy = []
    for _, r in lat.iterrows():
        vms = {"edge": ["edge1", "edge2", "fog"], "fog": ["fog"], "cloud": ["fog", "cloud"]}[r.arch]
        w = 0.0
        for vm in vms:
            u = r[f"vm_cpu_pct_{vm}"] / 100
            w += VCPU[vm] * (IDLE_W + (FULL_W - IDLE_W) * u)
        energy.append({"run_id": r.run_id, "arch": r.arch, "profile": r.profile, "offered_msg_s": r.offered_msg_s,
                       "interval_s": r.interval_s, "est_power_w": w})
    e = pd.DataFrame(energy)
    e.groupby(["arch", "offered_msg_s", "interval_s"]).est_power_w.median().reset_index().to_csv(os.path.join(a.out, "server_power_estimate.csv"), index=False)

    aq = lat[lat.aq_labelled_scored > 0].copy()
    aq["f1"] = 2 * aq.aq_precision * aq.aq_recall / (aq.aq_precision + aq.aq_recall)
    aq.groupby(["arch", "interval_s"])[["aq_recall", "aq_precision", "f1", "aq_flag_rate"]].median().reset_index().to_csv(os.path.join(a.out, "anomaly_quality.csv"), index=False)
    tot = aq[["aq_labelled_scored", "aq_flagged", "aq_true_positive", "aq_scored_in_window"]].sum()
    rec = tot.aq_true_positive / tot.aq_labelled_scored
    pre = tot.aq_true_positive / tot.aq_flagged
    base = tot.aq_labelled_scored / tot.aq_scored_in_window
    print("anomaly pooled recall %.3f precision %.3f f1 %.3f base_rate %.3f" % (rec, pre, 2 * rec * pre / (rec + pre), base))
    print(t[t.metric == "latency_p50_ms"][["profile", "offered_msg_s", "interval_s", "groups", "H", "p_chi2", "p_exact", "epsilon2"] + [x for x in t.columns if x.endswith("_holm")]].round(4).to_string())
    print(pd.DataFrame(lim).to_string())
    print(cs.round(4).to_string())


if __name__ == "__main__":
    main()
