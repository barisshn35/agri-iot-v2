import argparse
import collections
import csv
import json
import math
import os

import numpy as np
from scipy import stats

ARCHES = ["edge", "fog", "cloud"]
PROFILES = ["good", "rural", "poor"]
PAIRS = [("edge", "fog"), ("edge", "cloud"), ("fog", "cloud")]


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def fnum(x):
    return float(x) if x not in ("", None) else float("nan")


def run_latencies(data_dir, row):
    meta = json.load(open(os.path.join(data_dir, row["run_id"], "meta.json")))
    end = meta["window"]["end"]
    start = fnum(row["latency_from_ts"])
    if math.isnan(start):
        return np.array([])
    out = []
    for r in read_csv(os.path.join(data_dir, row["run_id"], "results.csv")):
        t = float(r["t_sensor"])
        if start <= t <= end:
            out.append(float(r["latency_ms"]))
    return np.asarray(out)


def cluster_median_ci(samples, rng, n_boot=2000):
    k = len(samples)
    if k < 2:
        return float("nan"), float("nan")
    meds = np.empty(n_boot)
    for b in range(n_boot):
        meds[b] = np.median(np.concatenate([samples[j] for j in rng.integers(0, k, k)]))
    return float(np.percentile(meds, 2.5)), float(np.percentile(meds, 97.5))


def cluster_diff_ci(sa, sb, rng, n_boot=2000):
    if len(sa) < 2 or len(sb) < 2:
        return float("nan"), float("nan")
    d = np.empty(n_boot)
    for b in range(n_boot):
        a = np.concatenate([sa[j] for j in rng.integers(0, len(sa), len(sa))])
        c = np.concatenate([sb[j] for j in rng.integers(0, len(sb), len(sb))])
        d[b] = np.median(a) - np.median(c)
    return float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))


def cliffs_delta(a, b):
    a = np.sort(a)
    b = np.sort(b)
    less = np.searchsorted(b, a, side="left").sum()
    greater = len(b) * len(a) - np.searchsorted(b, a, side="right").sum()
    return (greater - less) / (len(a) * len(b))


def rep_ratio(ma, mb):
    la = np.log(ma)
    lb = np.log(mb)
    va = la.var(ddof=1) / len(la)
    vb = lb.var(ddof=1) / len(lb)
    se = math.sqrt(va + vb)
    est = la.mean() - lb.mean()
    if se == 0:
        return math.exp(est), math.exp(est), math.exp(est), (0.0 if est != 0 else 1.0)
    df = (va + vb) ** 2 / ((va ** 2 / (len(la) - 1) if va else 0) + (vb ** 2 / (len(lb) - 1) if vb else 0))
    t = stats.t.ppf(0.975, df)
    p = 2 * stats.t.sf(abs(est) / se, df)
    return math.exp(est), math.exp(est - t * se), math.exp(est + t * se), float(p)


def holm(pvals):
    order = sorted(range(len(pvals)), key=lambda k: pvals[k])
    adj = [0.0] * len(pvals)
    running = 0.0
    m = len(pvals)
    for rank, k in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvals[k]))
        adj[k] = running
    return adj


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
            wr.writerow({k: ("" if isinstance(v, float) and math.isnan(v) else (round(v, 6) if isinstance(v, float) else v)) for k, v in r.items()})


def nanmed(values):
    v = [x for x in values if not math.isnan(x)]
    return float(np.median(v)) if v else float("nan")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("out_dir")
    a = ap.parse_args()
    rng = np.random.default_rng(20261119)
    runs = read_csv(os.path.join(a.out_dir, "runs.csv"))
    lat = [r for r in runs if r["experiment"] == "latency" and r["status"] == "ok"]
    groups = collections.defaultdict(list)
    for r in lat:
        groups[(r["arch"], r["profile"], int(r["devices"]), float(r["interval_s"]))].append(r)
    samples = {}
    cond_rows = []
    order = lambda kv: (ARCHES.index(kv[0][0]), PROFILES.index(kv[0][1]), kv[0][2] / kv[0][3], kv[0][3])
    for (arch, prof, n, i), rs in sorted(groups.items(), key=order):
        rs = sorted(rs, key=lambda r: int(r["rep"]))
        stable = [r for r in rs if r["regime"] == "stable"]
        per_rep = [run_latencies(a.data_dir, r) for r in stable]
        samples[(arch, prof, n, i)] = per_rep
        pooled = np.concatenate(per_rep) if per_rep else np.array([])
        lo, hi = cluster_median_ci(per_rep, rng)
        rep_med = [float(np.median(s)) for s in per_rep]
        cond_rows.append({
            "arch": arch, "profile": prof, "devices": n, "interval_s": i, "offered_msg_s": n / i,
            "reps": len(rs), "reps_stable": len(stable),
            "regimes": "/".join(r["regime"] for r in rs),
            "n_results": len(pooled),
            "median_ms": float(np.median(pooled)) if len(pooled) else float("nan"),
            "median_ci_lo_ms": lo, "median_ci_hi_ms": hi,
            "rep_medians_ms": "/".join(f"{v:g}" for v in rep_med),
            "rep_median_min_ms": min(rep_med, default=float("nan")),
            "rep_median_max_ms": max(rep_med, default=float("nan")),
            "p95_ms": float(np.percentile(pooled, 95)) if len(pooled) else float("nan"),
            "p99_ms": float(np.percentile(pooled, 99)) if len(pooled) else float("nan"),
            "median_pre_model_ms": nanmed([fnum(r["latency_p50_pre_model_ms"]) for r in stable]),
            "model_onset_s_median": nanmed([fnum(r["model_onset_s"]) for r in rs]),
            "processed_ratio_min": min(fnum(r["processed_ratio"]) for r in rs),
            "anomaly_coverage_median": nanmed([fnum(r["anomaly_coverage"]) for r in rs]),
            "decision_cpu_cores_median": nanmed([fnum(r["decision_cpu_cores_mean"]) for r in rs]),
            "decision_cpu_cores_p95_median": nanmed([fnum(r["decision_cpu_cores_p95"]) for r in rs]),
            "inference_ms_median": nanmed([fnum(r["inference_mean_ms"]) for r in rs]),
            "wan_kbit_s_median": nanmed([fnum(r["wan_kbit_s"]) for r in rs]),
            "wan_bytes_per_reading_median": nanmed([fnum(r["wan_bytes_per_reading"]) for r in rs]),
        })
    write_csv(os.path.join(a.out_dir, "latency_stats_by_condition.csv"), cond_rows)
    comps = []
    loads = sorted({(k[2], k[3]) for k in samples}, key=lambda t: (t[0] / t[1], t[1]))
    for prof in PROFILES:
        for (n, i) in loads:
            for x, y in PAIRS:
                sa = samples.get((x, prof, n, i), [])
                sb = samples.get((y, prof, n, i), [])
                if len(sa) < 2 or len(sb) < 2:
                    continue
                ma = [float(np.median(s)) for s in sa]
                mb = [float(np.median(s)) for s in sb]
                pa = np.concatenate(sa)
                pb = np.concatenate(sb)
                dlo, dhi = cluster_diff_ci(sa, sb, rng)
                ratio, rlo, rhi, p = rep_ratio(np.asarray(ma), np.asarray(mb))
                sep = "a<b" if max(ma) < min(mb) else ("a>b" if min(ma) > max(mb) else "overlap")
                comps.append({
                    "profile": prof, "devices": n, "interval_s": i, "offered_msg_s": n / i, "pair": f"{x}-{y}",
                    "reps_a": len(sa), "reps_b": len(sb), "n_a": len(pa), "n_b": len(pb),
                    "rep_medians_a_ms": "/".join(f"{v:g}" for v in ma), "rep_medians_b_ms": "/".join(f"{v:g}" for v in mb),
                    "median_a_ms": float(np.median(pa)), "median_b_ms": float(np.median(pb)),
                    "median_diff_ms": float(np.median(pa) - np.median(pb)), "diff_ci_lo_ms": dlo, "diff_ci_hi_ms": dhi,
                    "rep_ratio_a_over_b": ratio, "rep_ratio_ci_lo": rlo, "rep_ratio_ci_hi": rhi, "rep_welch_p": p,
                    "rep_separation": sep, "cliffs_delta": float(cliffs_delta(pa, pb)),
                })
    valid = [k for k, c in enumerate(comps) if not math.isnan(c["rep_welch_p"])]
    adj = holm([comps[k]["rep_welch_p"] for k in valid])
    for c in comps:
        c["rep_welch_p_holm"] = float("nan")
    for k, pa in zip(valid, adj):
        comps[k]["rep_welch_p_holm"] = pa
    write_csv(os.path.join(a.out_dir, "latency_comparisons.csv"), comps)
    outs = read_csv(os.path.join(a.out_dir, "outage.csv"))
    og = collections.defaultdict(list)
    for o in outs:
        og[(o["arch"], int(float(o["outage_s"])), o["store_forward"])].append(o)
    orows = []
    for (arch, d, sf), os_ in sorted(og.items(), key=lambda kv: (ARCHES.index(kv[0][0]), kv[0][1], kv[0][2])):
        def col(key):
            return [fnum(o[key]) for o in os_ if o.get(key) not in ("", None)]
        def med(key):
            v = col(key)
            return float(np.median(v)) if v else float("nan")
        g = col("longest_actuation_gap_s")
        st = col("stale_commands")
        orows.append({
            "arch": arch, "outage_s": d, "store_forward": sf, "reps": len(os_),
            "model_active_during_outage": "/".join(o.get("model_active_during_outage", "") for o in os_),
            "actuations_per_min_during_median": med("actuations_per_min_during"),
            "longest_gap_s_median": med("longest_actuation_gap_s"), "longest_gap_s_min": min(g, default=float("nan")), "longest_gap_s_max": max(g, default=float("nan")),
            "stale_commands_median": med("stale_commands"), "stale_commands_min": min(st, default=float("nan")), "stale_commands_max": max(st, default=float("nan")),
            "stale_latency_max_s_median": med("stale_latency_max_s"),
            "readings_delivered_during_median": med("readings_delivered_during"),
            "readings_delivered_frac_median": med("readings_delivered_frac"),
            "reading_delay_max_s_median": med("reading_delay_max_s"),
            "drain_after_up_s_median": med("drain_after_up_s"),
            "readings_broker": os_[0].get("readings_broker", ""),
        })
    write_csv(os.path.join(a.out_dir, "outage_by_condition.csv"), orows)
    print(f"conditions {len(cond_rows)} comparisons {len(comps)} outage groups {len(orows)}")


if __name__ == "__main__":
    main()
