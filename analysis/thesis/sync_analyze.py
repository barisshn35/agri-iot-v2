import argparse
import os

import numpy as np
import pandas as pd

KEY = ["arch", "profile", "devices", "interval_s"]


def q(v, p):
    v = np.asarray(v, dtype=float)
    return float(np.percentile(v, p)) if len(v) else float("nan")


def run_traffic(data_dir, row):
    d = os.path.join(data_dir, row.run_id)
    s = pd.read_csv(os.path.join(d, "sync.csv"))
    w0, w1 = row.window_start, row.window_start + row.window_s
    s = s[(s.rx_ts >= w0) & (s.rx_ts <= w1)]
    ev = s[s.kind == "event"]
    sm = s[s.kind == "summary"]
    a = pd.read_csv(os.path.join(d, "anomaly.csv"), usecols=["ts", "is_anomaly"])
    a = a[(a.ts >= w0) & (a.ts <= w1)]
    res = pd.read_csv(os.path.join(d, "results.csv"), usecols=["msg_id", "t_actuator"])
    res_w = res[(res.t_actuator >= w0) & (res.t_actuator <= w1 - 5)]
    allsync = pd.read_csv(os.path.join(d, "sync.csv"), usecols=["msg_id", "event"])
    got = set(allsync[allsync.event == "result"].msg_id.str.split("result.", n=1).str[1])
    secs = row.window_s
    return {
        "sync_msgs_s": len(s) / secs,
        "sync_result_s": (ev.event == "result").sum() / secs,
        "sync_anomaly_s": (ev.event == "anomaly").sum() / secs,
        "sync_summary_s": len(sm) / secs,
        "sync_payload_bytes_s": s.payload_bytes.sum() / secs,
        "sync_payload_share_anomaly": ev[ev.event == "anomaly"].payload_bytes.sum() / s.payload_bytes.sum() if len(s) else float("nan"),
        "event_delay_p50_ms": q((ev.rx_ts - ev.ts) * 1000, 50),
        "event_delay_p95_ms": q((ev.rx_ts - ev.ts) * 1000, 95),
        "summary_delay_p50_ms": q((sm.rx_ts - sm.window_end) * 1000, 50),
        "flag_rate": float(a.is_anomaly.mean()) if len(a) else float("nan"),
        "results_synced_frac": len(set(res_w.msg_id) & got) / len(res_w) if len(res_w) else float("nan"),
    }


def run_outage(data_dir, row, meta_outage):
    d = os.path.join(data_dir, row.run_id)
    down, up = meta_outage["down_ts"], meta_outage["up_ts"]
    s = pd.read_csv(os.path.join(d, "sync.csv"))
    res = pd.read_csv(os.path.join(d, "results.csv"), usecols=["msg_id", "t_actuator"])
    a = pd.read_csv(os.path.join(d, "anomaly.csv"), usecols=["msg_id", "ts", "is_anomaly"])
    exp_res = set(res[(res.t_actuator >= down) & (res.t_actuator < up)].msg_id)
    exp_an = set(a[(a.ts >= down) & (a.ts < up) & (a.is_anomaly.astype(str) == "True")].msg_id)
    ev = s[s.kind == "event"].copy()
    ev["src"] = ev.msg_id.str.split(".", n=1).str[1]
    got_res = ev[(ev.event == "result") & ev.src.isin(exp_res)]
    got_an = ev[(ev.event == "anomaly") & ev.src.isin(exp_an)]
    sm = s[(s.kind == "summary") & (s.window_end > down) & (s.window_start < up)]
    n_dev = int(row.devices)
    win = sorted(set(np.floor(np.arange(down, up, 1.0) / 60) * 60))
    exp_sm = n_dev * len(win)
    items = pd.concat([got_res, got_an])
    delays = items.rx_ts - items.ts
    last_rx = max(items.rx_ts.max() if len(items) else float("nan"), sm.rx_ts.max() if len(sm) else float("nan"))
    return {
        "results_during": len(exp_res), "results_synced": len(got_res),
        "results_synced_frac": len(got_res) / len(exp_res) if exp_res else float("nan"),
        "anomalies_during": len(exp_an), "anomalies_synced": len(got_an),
        "anomalies_synced_frac": len(got_an) / len(exp_an) if exp_an else float("nan"),
        "summaries_expected": exp_sm, "summaries_synced": len(sm),
        "summaries_synced_frac": min(1.0, len(sm) / exp_sm) if exp_sm else float("nan"),
        "event_delay_p50_s": q(delays, 50), "event_delay_max_s": float(delays.max()) if len(delays) else float("nan"),
        "drain_after_up_s": max(0.0, last_rx - up) if not np.isnan(last_rx) else float("nan"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sync_data")
    ap.add_argument("sync_out")
    ap.add_argument("full_out")
    a = ap.parse_args()
    runs = pd.read_csv(os.path.join(a.sync_out, "runs.csv"))
    full = pd.read_csv(os.path.join(a.full_out, "runs.csv"))
    import json
    lat = runs[runs.experiment == "latency"].copy()
    rows = []
    for _, r in lat.iterrows():
        rows.append({**{k: r[k] for k in ["run_id", "arch", "profile", "devices", "interval_s", "offered_msg_s", "rep", "regime", "wan_kbit_s", "wan_bytes_per_reading", "latency_p50_ms"]}, **run_traffic(a.sync_data, r)})
    t = pd.DataFrame(rows)
    t.to_csv(os.path.join(a.sync_out, "sync_latency_runs.csv"), index=False)
    cols = ["wan_kbit_s", "wan_bytes_per_reading", "sync_msgs_s", "sync_result_s", "sync_anomaly_s", "sync_summary_s", "sync_payload_share_anomaly", "flag_rate", "event_delay_p50_ms", "event_delay_p95_ms", "summary_delay_p50_ms", "results_synced_frac"]
    g = t.groupby(KEY + ["offered_msg_s"])[cols].median().reset_index()
    fl = full[full.experiment == "latency"]
    cloud = fl[fl.arch == "cloud"].groupby(["profile", "devices", "interval_s"])[["wan_kbit_s", "wan_bytes_per_reading"]].median().rename(columns=lambda c: "cloud_" + c).reset_index()
    g = g.merge(cloud, on=["profile", "devices", "interval_s"], how="left")
    g["wan_reduction_vs_cloud"] = 1 - g.wan_kbit_s / g.cloud_wan_kbit_s
    ff = fl[fl.regime == "stable"].groupby(KEY).latency_p50_ms.apply(lambda s: "/".join(f"{v:g}" for v in s)).rename("full_rep_p50_ms")
    sf = t[t.regime == "stable"].groupby(KEY).latency_p50_ms.apply(lambda s: "/".join(f"{v:g}" for v in s)).rename("sync_rep_p50_ms")
    fm = fl[fl.regime == "stable"].groupby(KEY).latency_p50_ms.median().rename("full_p50_ms")
    smd = t[t.regime == "stable"].groupby(KEY).latency_p50_ms.median().rename("sync_p50_ms")
    g = g.merge(pd.concat([ff, sf, fm, smd], axis=1).reset_index(), on=KEY, how="left")
    g["latency_change_ms"] = g.sync_p50_ms - g.full_p50_ms
    g.to_csv(os.path.join(a.sync_out, "sync_traffic_by_condition.csv"), index=False)
    out = runs[runs.experiment == "outage"]
    orows = []
    for _, r in out.iterrows():
        m = json.load(open(os.path.join(a.sync_data, r.run_id, "meta.json")))
        orows.append({"run_id": r.run_id, "arch": r.arch, "outage_s": r.outage_s, "store_forward": r.store_forward, "rep": r.rep, "devices": r.devices, **run_outage(a.sync_data, r, m["outage"])})
    o = pd.DataFrame(orows)
    o.to_csv(os.path.join(a.sync_out, "sync_outage_runs.csv"), index=False)
    oc = ["results_during", "results_synced_frac", "anomalies_synced_frac", "summaries_synced_frac", "event_delay_p50_s", "event_delay_max_s", "drain_after_up_s"]
    og = o.groupby(["arch", "outage_s", "store_forward"])[oc].median()
    og["results_synced_frac_min"] = o.groupby(["arch", "outage_s", "store_forward"]).results_synced_frac.min()
    og.reset_index().to_csv(os.path.join(a.sync_out, "sync_outage_by_condition.csv"), index=False)
    pd.set_option("display.width", 250)
    print(g[KEY + ["wan_kbit_s", "cloud_wan_kbit_s", "wan_reduction_vs_cloud", "sync_anomaly_s", "flag_rate", "event_delay_p50_ms", "results_synced_frac", "full_p50_ms", "sync_p50_ms"]].round(3).to_string())
    print(og.round(3).to_string())


if __name__ == "__main__":
    main()
