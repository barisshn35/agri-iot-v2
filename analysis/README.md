# analysis

Turns the run folders written by `experiments/` into the tables, figures and `manifest.json` of the thesis, grouped by research question. Specification section 4.6. The panel shows this output and computes nothing itself.

```
python -m analysis.run <data folder>
python -m analysis.run experiments/data --matrix full --out analysis/out
```

Run from the repository root with the Python of `analysis/.venv`. The default output is `analysis/out`, which the panel finds through its default `ANALYSIS_OUTPUT_DIR` (`../analysis/out`). Each run replaces the RQ folders, `manifest.json`, `load_report.csv` and `runs.csv` there.

`<data folder>` is a matrix folder or the folder above it. Field folders `field-f1`, `field-f2` and `field-laptop-energy` are always read when present, also one level deeper (`field-f1/desktop/<run_id>`). Two virtual matrices in one folder, such as `pilot` and `full`, are refused unless `--matrix` chooses one, because they would be pooled.

| Option | Effect |
|---|---|
| `--out` | Output folder |
| `--matrix NAME` | Virtual matrix to use, can repeat |
| `--params FILE` | JSON that overrides fields of `Params` in `config.py`. Unknown keys are refused |
| `--limits FILE` | Scalability thresholds. Default `analysis/scalability_limits.json`. An invalid file gives exit code 2 and leaves the output folder as it was |
| `--seed`, `--n-boot`, `--lang`, `--formats` | Single overrides |

Exit codes: 0 done, 1 done but no `ok` run, 2 bad arguments, a missing folder or pooled matrices.

## Output

```
manifest.json  runs.csv  load_report.csv  tables/
rq1_performance/    panel_summary.json  *.csv  tables/*.md *.tex  figures/*_{en,tr}.{png,svg}
rq2_resilience/     same
rq3_cost_security/  same
```

| Folder | CSV | Content |
|---|---|---|
| `rq1_performance` | `latency_summary`, `latency_good`, `latency_rural`, `latency_poor` | Message level, with `n` beside every percentile |
| | `latency_runs`, `latency_run_level` | Run level: each run's p50 and p95 is one observation |
| | `kruskal`, `dunn` | Both levels. Families `arch`, `profile`, `arch_profile` within each stratum |
| | `scaling_runs`, `scaling`, `scaling_limits` | Loss, throughput, p95, limit |
| | `clock_report` | Negative durations |
| `rq2_resilience` | `outage_runs`, `outage` | Decisions during the outage, lost messages, recovery time |
| | `field_f2_runs`, `field_f2` | Field F2, with link outages per run |
| | `field_f2_<label>_runs`, `field_f2_<label>` | Field F2 of another hub (`hub_label`, `hub_profile`), never pooled with the main campaign |
| `rq3_cost_security` | `cloud_bytes_runs`, `cloud_bytes` | Router counters |
| | `resources_roles`, `resources_overhead`, `resources_vm` | Services by VM role with `vsensors` as the `load_generator` row, tools, VMs |
| | `server_energy_runs_tahmini`, `server_energy_tahmini` | Power estimate |
| | `compute_traffic`, `compute_traffic_conditions`, `compute_traffic_runs` | RQ3b: inference time, decision service CPU and memory, traffic. The first is the main table, per architecture at the reference condition |
| | `inference_runs`, `inference` | Inference time |
| | `anomaly_validity_runs`, `anomaly_validity` | Validity check of the setup, not a result: precision, recall, F1, flag rate, chance baseline |
| | `field_f1_runs`, `field_f1`, `field_f1_wifi`, `field_f1_weak_check`, `field_sensors` | Field F1, weak against normal Wi-Fi, the 6 dB check of every weak run, and sensor values |
| | `field_f1_<label>_runs`, `field_f1_<label>` | Field F1 of another hub, such as `field_f1_laptop` or `field_f1_desktop_constrained` |
| | `field_hub_power_runs`, `field_hub_power`, `field_hub_power_blocks` | Hub power by `hub_label`, `hub_profile`, architecture and source, and minus the idle power; per battery block the battery % at the start and the architecture means |

`panel_summary.json` follows `docs/monitoring.md` and `monitor/app/panel_summary.schema.json`. Charts with values get figures. A chart without values is still present, so the panel can say so, and it has no figure.

### Manifest

`outputs` lists each file with `path`, `sha256`, `bytes`, `description` and `input_group`. `input_groups` maps a group to the input files, relative to the data folder. `input_files` holds `sha256` and `bytes` of every input. The groups keep the file small: the panel refuses a manifest above 8 MB, and a list per output would approach that at 324 runs. `code_sha256` hashes the sources of this folder with LF line ends and replaces a commit id, so the same code gives the same bytes in or out of a Git checkout. There are no timestamps or absolute paths. `input_groups` of statistics never name an excluded run.

## Reproducibility

The same input and parameters give the same bytes, on the same platform and pinned versions. Every random draw uses a generator seeded from `sha256(seed, key)`, so order does not matter. Figures use `svg.hashsalt`, `Date` and PNG `Software` removed, and the DejaVu font shipped with matplotlib. Results are not promised to be identical between Windows and Linux for PNG, since rendering libraries may differ.

## Which runs count

Only status `ok`. `invalid`, `incomplete`, `failed`, `interrupted`, an unknown status, an unreadable `meta.json` or an unusable condition are excluded and listed in `load_report.csv` with severity `excluded` and the reason, including gaps and missing containers. `_attempts/` is ignored. Warnings do not exclude: failed profile check on an `ok` run, clock offset above 1 ms, dropped scoring, partial labels.

## Definitions

| Item | Definition |
|---|---|
| Window | Results with `t_sensor` inside `window` |
| Clock rule | A duration in [-1 ms, 0) becomes 0. Below -1 ms the record is removed and counted in `clock_report` |
| Percentiles | Linear interpolation (R type 7) |
| CI | 95 % percentile bootstrap, 2000 resamples, seeded. Above 20000 samples, order-statistic CI for quantiles and t interval for the mean |
| p99 threshold | `min_n_p99` = 100 samples per condition. Below it p99 and its CI are empty, `p99_status` says why, the panel point is null. A 10-device, 600 s run has about 29 results, so three runs still fall below it |
| Run p95 with few samples | `run_p95_status` is `low_n_below_20` under `min_n_run_p95` |
| Effect size | ε² = H / (n - 1) |
| Message level | Valid as a description only: messages of one run share queue and network state, so they are not independent. Interpret the run level |
| Loss | `1 - processed / published` at the `final` moment, with `processed` the `decision_messages_total{kind=sensor,result=ok}` and `published` the `vs_messages_published_total`. Whole run, because services restart per run and this has no window-edge effects |
| Throughput | Processed readings in the window per second |
| Scalability limit | Smallest device count where the mean run p95 or the loss exceeds a threshold. Per architecture, profile, interval and threshold. See "Scalability thresholds" |
| Reference condition | The bar charts use `ref_devices` 100, `ref_interval_s` 5 and, for RQ2 and RQ3, `ref_profile` rural. When absent, the condition with the most samples. The note under the chart states it. CSV files with all conditions stand beside |

### Scalability thresholds

`scalability_limits.json` holds a list `limits`. Each entry has `name` (`[a-z0-9_]{1,24}`), `label` {`en`, `tr`}, `p95_ms` above 0 and `loss_pct` at least 0. One entry must be named `primary`. Other keys, repeated names or wrong types are refused. The committed file has `primary` 500 ms and 1 %, and `sensitivity` 1000 ms and 1 %. These values are assumptions to review.

`scaling_limits.csv` has one row per architecture, profile and interval, with `limit_devices_<name>`, `limit_by_p95_<name>`, `limit_by_loss_<name>`, `criterion_<name>` and `result_<name>` for each limit, side by side. `rq1_scaling_limits_table` shows them in the panel. `rq1_scaling_p95` and `rq1_scaling_loss` mark every threshold and limit, and thresholds that coincide share one line. In figures and in the panel a limit or threshold other than `primary` is dotted, and in figures a `primary` limit is a solid vertical line.

`manifest.json` records the file as an input under `scalability_limits`, with `file`, `sha256` and the values. The default file is also part of `code_sha256`.

### Permutation p value

For each run-level test, the p value is the share of assignments of the runs to the groups whose statistic reaches the observed one, using ranks with ties kept, so it is a true Kruskal-Wallis permutation test.

- Exact when the design has at most `perm_exact_limit` (100000) distinct assignments: `p_method` is `exact(N)`. Every design with 3 repetitions and up to 3 groups qualifies; 3 groups of 3 give `exact(1680)`.
- Otherwise Monte Carlo with `perm_monte_carlo` (20000) permutations and a generator seeded by test and stratum, `p = (1 + hits) / (B + 1)`, `p_method` is `monte_carlo(20000)`. The `arch_profile` family with 9 groups uses this.

With 3 groups of 3 and full separation, H = 7.2, the asymptotic p is about 0.027 and the exact p is 6/1680, about 0.004. Dunn stays asymptotic.

### Outage

`down_ts` and `up_ts` come from `outage.csv`.

| Column | Definition |
|---|---|
| `decisions_during_outage` | Results with `t_decision` inside the outage. A result exists per valve command, not per reading |
| `continuity_ratio` | Those decisions divided by the count expected at the rate before the outage |
| `lost_messages` | `vs_messages_published_total` at `final` minus readings with `broker` equal to the primary broker |
| `recovery_s` | From `up_ts` until the first live reading arrived and the last replayed one arrived, whichever is later. `rx_ts` is on the Monitoring clock, `up_ts` on the Router clock |
| `first_decision_after_up_s`, `sf_drain_seconds` | Reported as checks |

### Resources and power

Traffic to the cloud is `tx_bytes` of `wan-b`, from the cloud is `tx_bytes` of `wan-a`, both end minus start of the window, per hour. Service totals use only `container_*` series. `overhead_*` rows are in `resources_overhead` and never in a total. CPU and memory are summed per VM role, so `edge` holds all Edge VMs.

`vsensors` generates the load and is not part of any architecture. `resources_roles`, `rq3_cpu` and `rq3_memory` leave it out of the `edge` role and report it as its own `role` value `load_generator` (load generator / yük üreteci), which enters no total. In the `fog` and `cloud` placements the Edge VMs run nothing else, so the `edge` row is 0 there.

`power_model.json`: `P_vm = vCPU × (3 W + 6 W × u)` per VM, with `u` the mean `vm_cpu_pct` of the window (Fan, Weber and Barroso 2007). The old file listed the router in `roles_included`, which was wrong. The total covers Edge, Fog and Cloud. `router_w_tahmini` and `monitoring_w_tahmini` are separate columns outside the total, and the access VM is not reported. Measure columns end in `_tahmini`. VM CPU includes the monitoring tools running there. An Edge VM that runs an architecture service in that placement, the decision service, the broker or the gateway per `infra/compose/placement.tsv`, stays in the total, except for the CPU of `vsensors`. That is the `edge` placement: `load_generator_w_tahmini` gets 6 W times the `vsensors` CPU cores, limited so that it never takes more than the part above idle, and `edge_w_tahmini` keeps the rest, including idle power and the monitoring tools. An Edge VM that runs no architecture service belongs to the load generator as a whole. That is the `fog` and `cloud` placements, where those VMs run only `vsensors`: its whole estimate goes to `load_generator_w_tahmini`, idle power and monitoring tools included, and `edge_w_tahmini` is 0, as the `edge` row of `resources_roles` is. `edge_w_tahmini` plus `load_generator_w_tahmini` always equals the estimate of the Edge VMs. The load generator enters no total and no `wh_per_1k_readings_tahmini`. In the `edge` placement, an Edge VM without a `vsensors` CPU series leaves `edge_w_tahmini` and the total empty and the run gets the `no_vm_cpu` warning, so no unseparated value reaches a table. `fog` and `cloud` need no such series. `resources_vm` stays the plain VM measurement and still includes `vsensors`. `manifest.json` records the hash of `placement.tsv`.

### RQ3b: computation and traffic

`rq3b_compute_traffic_table` is the main table of RQ3b and `rq3b_compute_traffic_chart` its figure. Each row is one architecture at the reference condition, with means over runs and bootstrap CI: `inference_ms`, `decision_cpu_cores`, `decision_memory_mb`, `to_cloud_mb_per_h`, `from_cloud_mb_per_h`. The decision columns hold only the `decision` service on the VMs of the role named by the placement of the run, summed over the Edge VMs in `edge`. A `decision` series on any other VM, stopped or not, is ignored. A run with no series on the deciding VMs has empty cells, never 0. The figure shows each metric as a share of its largest architecture, since the units differ. `rq3_inference_time` pools all conditions, so its values differ from the table.

### Anomaly validity check

Precision, recall and F1 check the setup and do not compare the architectures. They are in `rq3_anomaly_validity_table` only, and no figure shows them. `docs/anomaly-detection.md` gives the limit of the method and why F1 is about 0.04.

The join is on `msg_id`. `labels.csv` has no such column, so the id is built as `<run_id>.<device_id>.<seq>`, the rule of `experiments/README.md`. `anomaly.ts` is the scoring time, so it is never used for the join, only for the window. A file `partial-labels.csv` is not ground truth: such a run gets no precision, recall or F1.

| Metric | Definition |
|---|---|
| Point level | Over scored readings. Labelled and flagged is `tp` |
| `flag_rate`, `prevalence` | Flagged share and labelled share of the scored readings |
| Point chance | A flagger independent of the labels at the same flag rate: precision = prevalence, recall = flag rate |
| Episode | Labelled readings with the same `device_id` and `episode`. Scored when at least one of its readings was scored |
| Episode level | `episode_tp` is a scored episode with a flagged reading, `episode_fn` one without, `episode_fp` a run of consecutive flagged readings outside the labels |
| Episode chance | Expected values at the same flag rate: an episode with L scored readings is hit with `1 - (1 - f)^L`, and false alarm runs number `normal × f × (1 - f)` |
| `labels_unscored` | Labelled readings in the window without a score: before the first training, or dropped |

Precision, recall and F1 are undefined, not 0, when there are no labelled positives. A run with no scored episode has undefined episode metrics, is counted in `runs_zero_scored_episodes` and is left out of the run means. Its false alarms still count in the pooled tier values. A run that missed its episodes has F1 0.

Tier tables pool counts over labelled runs. `f1_run` columns are means over runs where defined, with bootstrap CI. Expect near-chance values and low counts. `decision_anomaly_dropped_total` and `runs_with_dropped_scoring` show readings left unscored, which matters most on the 0.25 CPU edge.

Inference time is `decision_inference_seconds_sum / count`, end minus start of the window, per run. The counters give a mean only.

## Field input format

M7 writes this format. The same rules hold as for virtual runs: CSV with `,`, LF, header, UTF-8, epoch seconds, status `ok` only, `_attempts/` ignored. The physical results are never merged with virtual results.

```
<data folder>/field-f1/<run_id>/  meta.json  power.csv  results.csv  traffic.csv  readings.csv
<data folder>/field-f2/<run_id>/  meta.json  fault.csv  actuator.csv  events.csv  readings.csv
<data folder>/<matrix>/<hub_label>/<run_id>/  the same files and hub_power.csv
<data folder>/_idle/<hub_label>/<UTC time>/  idle.json  hub_power.csv
```

Only runs with `hub_label` `desktop` and `hub_profile` `full`, the defaults when `meta.json` has neither, enter the main F1 and F2 tables. Every other pair gets its own tables.

### meta.json

| Key | Content |
|---|---|
| `run_id`, `status`, `error`, `gaps`, `warnings` | As in `experiments/README.md` |
| `matrix.name` | `field-f1` or `field-f2`. This selects the analysis |
| `window` | `start`, `end`, `seconds` |
| `condition` F1 | `arch`, `tls` (boolean), `rep`, `wifi` (`normal` or `weak`, `normal` when absent) |
| `wifi_link` F1 | Downlink RSSI from the node heartbeats in `window.<node>.rssi_dbm`, uplink from `iw station dump` in `stations.start.<node>` and `stations.end.<node>`, `link_lost` events in the window, `method`, `block`. Missing parts give empty values |
| `condition` F2 | `arch`, `fault` (`wan`, `hub`, `node`), `fault_s`, `rep` |
| `hub_label`, `hub_profile` | Which hub ran the run, and whether its Fog containers were limited |
| `hub_power` | Summary of `hub_power.csv`; the analysis integrates the file over the window itself |
| `link_outages` | Per node `link_lost`, `down_total_s`, `down_max_s`, `open` |
| `firmware_check` | `n1_wifi_ps` and `n2_wifi_ps` from the first heartbeat |
| `expected_readings` F2 | Device id to the count of readings the device should have delivered in the window, such as `{"n1": 96, "n2": 48}`. Without it the data loss is empty and a warning appears |

### CSV files

| File | Columns |
|---|---|
| `power.csv` | `run_id,msg_id,device_id,ts,arch,tls,current_ma,voltage_v,power_mw,rx_ts`: `agri/power/+`. Energy uses `device_id` `n1` |
| `results.csv` | The columns of the virtual `results.csv`. Uses `t_sensor` and `latency_ms` |
| `traffic.csv` | One row: `run_id,ts_start,ts_end,wan_tx_bytes,wan_rx_bytes,wan_messages,mgmt_bytes,wifi_tx_bytes,wifi_rx_bytes`. Differences over the window. `wan_*` is only hub to and from Cloud:8883. Tunnel traffic is only in `mgmt_bytes`. `wan_tx_bytes` is the data leaving the field |
| `readings.csv` | `run_id,msg_id,device_id,ts,soil_moisture,soil_moisture_30,soil_temp_c,temp_c,humidity,pressure_hpa,lux,rain,sensor_faults,stimulus,probe_moisture,probe_raw,probe_raw_30,rx_ts`. Values as received, empty when not sent. `stimulus` is `true` on N1 readings of a stimulus run |
| `fault.csv` | One row: `run_id,fault,target,requested_s,start_ts,end_ts,exit_code` |
| `actuator.csv` | `run_id,msg_id,device_id,ts,action,reason,rx_ts`: `agri/actuator/+`. `msg_id` endings `.link_lost`, `.max_run`, `.no_flow` count as safety events, not as decisions |
| `events.csv` | `run_id,ts,node,event,target`. `event` is `wan_down`, `wan_up` for fault `wan`, `link_lost`, `link_back` for `hub`, `node_lost`, `node_back` for `node` |

### Field metrics

| Metric | Definition |
|---|---|
| `n1_mwh_per_h` | Trapezoid over `power_mw`, skipping intervals longer than `max_gap_factor` (5) times the median sample interval, scaled to the covered time |
| `tls_extra_*` | On a TLS row with normal Wi-Fi, the mean minus the mean of the same architecture without TLS and with normal Wi-Fi. Weak rows have none |
| `n1_downlink_rssi_dbm`, `n1_uplink_rssi_dbm` | Hub to node: mean `wifi_rssi` of the N1 heartbeats in the window. Node to hub: mean of `signal avg` (else `signal`) of N1 in the station list at the window start and end. The same for N2 in `field_f1_runs` |
| `n1_link_lost` | `link_lost` status events of N1 with `ts` in the window: each one is a lost connection, so this counts the reconnects |
| `n1_down_total_s`, `n1_down_max_s` | Total and longest outage of N1 in the window. An outage runs from `link_lost.ts` (node clock) to the next message of that node that reached the broker, `rx_ts` (hub clock). Both clocks follow the hub chrony, so the error is small. The outage starts when the node noticed the loss, not when the link failed, and one still open at the window end stops there. The same for N2, in F1 and F2 |
| `n1_wifi_ps`, `n2_wifi_ps`, `wifi_ps_ok` | The Wi-Fi power save mode in the first heartbeat of each node. `wifi_ps_not_none` warns when it is not `none`, `wifi_ps_unknown` notes a firmware that does not send it |
| `field_f1_wifi` | Per architecture, TLS off, weak against normal Wi-Fi for N1 mWh/h, mean power, latency p50 and p95, Wi-Fi MB/h, both RSSI directions, `n1_link_lost`, `n1_down_total_s` and `n1_down_max_s`: bootstrap means with intervals, `weak_minus_normal`, exact permutation p at run level as in RQ1, Cliff's delta |
| `rssi_not_lowered` | Warning per weak run and direction when its RSSI is less than 6 dB below the median of the normal TLS-off runs of the same architecture. `downlink_lowered` and `uplink_lowered` in `field_f1_runs`. `rssi_unknown` when there is nothing to compare |
| `weakened` | Per weak run: `true` when every direction it can use is at least 6 dB below the normal median of its architecture, `false` when one is not, `unknown` when the station sample at the window start or end is missing. With `uplink_measured: false` (`field_ap: external`) only the downlink is used, noted as `uplink_unmeasured`. `weakened_unknown` warns, and `field_f1_weak_check` lists the weak runs with the unknown ones first |
| `weak_block` | Note when weak runs ran as one block after the normal runs (`physical`): the Wi-Fi effect is then not separated from an order or time effect |
| `field_hub_power` | Per run, the battery power is the mean of `battery_w` in the window and the RAPL power the energy difference over the window divided by its length. `idle_w` is the mean of the `hub-idle` measurements of the same `hub_label`, `hub_profile` and source; `net_w` is the run power minus it. Means and 95 % intervals are bootstrapped over runs. The desktop has RAPL only, the laptop battery and RAPL |
| `field_exit_mb_per_h` | `wan_tx_bytes` per hour |
| `decisions_during_fault` | `n1` confirmations with `ts` inside the fault, safety events apart |
| `pump_open_s`, `pump_open_at_end_runs` | From the last action before the fault, closed if none |
| `lost_readings`, `loss_pct` | Per device, `expected_readings` minus unique readings in the window, not below 0 |
| `detection_s`, `recovery_s` | First down event at or after `start_ts` minus `start_ts`; first up event at or after `end_ts` minus `end_ts`. Expected in every run: an empty `detection_s` adds the warning `no_detection` |
| `link_lost_close` | Per run `yes`, `missing` or `n/a`; per cell `<yes>/<runs>` or `n/a`. A `.link_lost` stop of `n1` inside the fault is expected only for the `hub` fault in `fog` and `cloud`, and `missing` there adds the warning `no_link_lost`. In `edge` the pump stays on the node by design, and the `wan` and `node` faults leave the link to the hub up, so these cells are `n/a` and never count as missing data |
| `stimulus` | Per run, true when `meta.json` has a `config.stimulus`. Then `soil_moisture` in `readings.csv` is the value fed to the rule, and `field_sensors.csv` takes `probe_moisture`, the real 10 cm probe, for those rows |

### Placeholders

A node sends only what it measures, so `readings.csv` has empty cells for the rest: `temp_c` and `humidity` of `n1`, `soil_moisture`, `soil_moisture_30` and `soil_temp_c` of `n2`. Empty cells are dropped before any statistic and never count as 0. `field_sensors.csv` has a row only for a device and field with at least one value. The `faults` column of `field_sensors.csv` counts the readings that named the field in `sensor_faults`. A field with faults and no value has a row with `n` 0 and empty statistics.

## Synthetic data

```
python -m analysis.make_fake_data <folder> [--scale tiny|small] [--seed N] [--invalid N] [--incomplete N] [--missing-containers N] [--failed N] [--interrupted N] [--partial-labels N] [--dropped-scoring N] [--zero-episode-runs N] [--field-excluded N]
```

Writes every file of "Run data layout" in `experiments/README.md` and the field format above, deterministically. Excluded runs carry a latency of 9,000,000 ms so a leak into statistics shows at once, and `_attempts/` has the same poison. The values are invented for testing and mean nothing. Anomaly rows cover at most 10 devices per run, to keep the folder small. `tiny` is 117 virtual runs at {10, 100, 500} devices, `small` adds counts and the 1 s interval.

## Carried over and corrected

Ported from the old `analysis/`: statistics, bootstrap, Dunn, Holm, Cliff delta, trapezoid, plot style, manifest writer.

| Old | Now |
|---|---|
| `roles_included` held the router | Router and monitoring are separate |
| Message p99 printed from any n | Suppressed under the threshold |
| Only asymptotic Kruskal-Wallis | Exact or seeded Monte Carlo permutation p at run level |
| Anomaly join on `(device, ts)` and `infer_ms` from messages | `msg_id` join; `ts` is scoring time. Inference from the histogram. Point and episode metrics with chance baselines |
| Loss from window differences | Whole-run counters at `final`, free of window-edge effects |
| `code_version` and absolute `data_root` in the manifest | Hash of the sources, relative inputs |
| One figure folder | Grouped by research question, figures drawn from the same data as the panel |

Removed: the `agri_exp` cross-check and bridge, parquet input, the `continuous` and `local` energy modes, and ECDF and box plots. Add them back from the old code if the thesis needs them.

## Thesis scripts

`analysis/thesis/` holds the scripts that produced the thesis results of the `full`, `sync` and `procml` matrices (November 2026). They are separate from `analysis.run`, read the run folders directly and are kept as they were run; `code_sha256` does not cover them. Dependencies are the pinned `numpy`, `pandas`, `scipy` and `matplotlib` of `requirements.txt`.

Run from the repository root with the Python of `analysis/.venv`, in this order:

```
python -m analysis.thesis.analyze        <data/full> <out_full>
python -m analysis.thesis.stats          <data/full> <out_full>
python -m analysis.thesis.decompose      <data/full> <out_full>
python -m analysis.thesis.analyze        <data/sync> <out_sync>
python -m analysis.thesis.sync_analyze   <data/sync> <out_sync> <out_full>
python -m analysis.thesis.sync_figures   <out_sync>
python -m analysis.thesis.thesis_stats   <data/full> <out_full> <out_thesis>
python -m analysis.thesis.thesis_figures <out_full> <out_sync> <out_thesis>
python -m analysis.thesis.analyze        <data/procml> <out_procml>
python -m analysis.thesis.decompose      <data/procml> <out_procml>
```

`<data/...>` is a matrix folder of `experiments/data`. Every subfolder with a `meta.json` is a run; for a repeated run the highest `attempt` is kept. `analyze` also takes `--no-figures`.

Inputs per run: `meta.json` (`condition`, `window`, `status`, `attempt`, `outage`, `counters`, `clock_window`), `results.csv`, `anomaly.csv`, `labels.csv`, `resources.csv`, `service_metrics.csv`, `router_counters.csv`, for outage runs `readings.csv`, for sync runs `sync.csv`.

| Script | Output |
|---|---|
| `analyze` | `runs.csv` (one row per run), `outage.csv`, `latency_by_condition.csv`, `capacity.csv`, `figures/fig_latency_stable`, `fig_capacity`, `fig_anomaly_coverage`, `fig_wan_traffic`, `fig_outage` (PNG, Turkish labels) |
| `stats` | `latency_stats_by_condition.csv` (cluster bootstrap CI of the median), `latency_comparisons.csv` (pairwise, Welch test on log run medians, Holm), `outage_by_condition.csv` |
| `decompose` | `latency_decomposition_runs.csv`, `latency_decomposition.csv`: sensor to decision and decision to actuator before and after the model onset, 5 s interval, stable runs |
| `sync_analyze` | In `<out_sync>`: `sync_latency_runs.csv`, `sync_traffic_by_condition.csv` (WAN against the cloud runs of `<out_full>`), `sync_outage_runs.csv`, `sync_outage_by_condition.csv` |
| `sync_figures` | `<out_sync>/figures/fig_sync_wan.png`, `fig_sync_outage.png` (Turkish labels) |
| `thesis_stats` | In `<out_thesis>`: `runlevel_tests.csv` (Kruskal-Wallis with exact permutation p, Dunn, Holm), `conditions.csv`, `scalability_limits.csv`, `clock_offsets.csv`, `clock_offsets_summary.csv`, `server_power_estimate.csv`, `anomaly_quality.csv` |
| `thesis_figures` | `<out_thesis>/figures/fig4_latency.png`, `fig5_scalability.png`, `fig6_outage.png`, `fig7_wan.png` (English labels) |

Latency statistics are computed from the part of the window after anomaly scoring started (`model_onset`, the first `anomaly.csv` row, written as `latency_from_ts` in `runs.csv`), and the statistics are at run level: each run's percentile is one observation.

`tests/test_thesis.py` builds a small synthetic campaign with `tests/thesis_data.py`, runs every script in the order above and checks the CSV files and figures. The values are invented and mean nothing.

## Tests

Linux: `python3.12 tools/run_tests.py analysis`

Windows: `py -3.12 tools\run_tests.py analysis`

The suite generates the synthetic campaign twice in different folders with different `PYTHONHASHSEED` values and compares every output byte, including PNG and SVG. It validates each `panel_summary.json` against the panel schema and loads the output through `monitor/app/comparison.py`, importing that one file. `monitor/tests/test_comparison_real_output.py` does the same from the monitor venv by running this package with `analysis/.venv` or `ANALYSIS_PYTHON`. It skips with the reason when neither exists, since the panel venv must stay without numpy and matplotlib. `tools/packages.txt` runs `monitor` before `analysis`, so on a fresh CI machine it skips and this suite covers the check.
