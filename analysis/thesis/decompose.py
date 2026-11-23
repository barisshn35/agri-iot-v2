import argparse
import os

import numpy as np
import pandas as pd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("out_dir")
    a = ap.parse_args()
    runs = pd.read_csv(os.path.join(a.out_dir, "runs.csv"))
    sel = runs[(runs.experiment == "latency") & (runs.regime == "stable") & (runs.interval_s == 5.0)]
    rows = []
    for _, x in sel.iterrows():
        res = pd.read_csv(os.path.join(a.data_dir, x.run_id, "results.csv"))
        res = res[(res.t_sensor >= x.window_start) & (res.t_sensor <= x.window_start + x.window_s)]
        post = res.t_sensor >= x.latency_from_ts
        for phase, g in (("pre_model", res[~post]), ("model_active", res[post])):
            if len(g) < 5:
                continue
            rows.append({
                "run_id": x.run_id, "arch": x.arch, "profile": x.profile, "offered_msg_s": x.offered_msg_s, "rep": x.rep, "phase": phase, "n": len(g),
                "latency_ms": float(g.latency_ms.median()),
                "sensor_to_decision_ms": float(np.median((g.t_decision - g.t_sensor) * 1000)),
                "decision_to_actuator_ms": float(np.median((g.t_actuator - g.t_decision) * 1000)),
            })
    per_run = pd.DataFrame(rows)
    per_run.to_csv(os.path.join(a.out_dir, "latency_decomposition_runs.csv"), index=False)
    cols = ["latency_ms", "sensor_to_decision_ms", "decision_to_actuator_ms"]
    agg = per_run.groupby(["arch", "profile", "offered_msg_s", "phase"])[cols].median().unstack("phase")
    agg.columns = [f"{c}_{p}" for c, p in agg.columns]
    for c in cols:
        agg[f"{c}_increase"] = agg[f"{c}_model_active"] - agg[f"{c}_pre_model"]
    agg.round(2).reset_index().to_csv(os.path.join(a.out_dir, "latency_decomposition.csv"), index=False)
    print(agg[[f"{c}_increase" for c in cols]].round(1).to_string())


if __name__ == "__main__":
    main()
