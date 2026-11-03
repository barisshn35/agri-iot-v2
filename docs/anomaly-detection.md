# Anomaly detection: limit of the method

F1 in this thesis is a validity check of the setup. It is not a measure of the architectures. The comparison of edge, fog and cloud in RQ3b rests on inference time, CPU, memory and traffic.

The detector in `services/decision` is unchanged: an Isolation Forest per device, window 120 samples, contamination 0.02. This document states what that method can and cannot show.

## Where the numbers appear

| Id | Content |
|---|---|
| `rq3b_compute_traffic_table`, `compute_traffic.csv` | RQ3b main table: inference time, decision service CPU and memory, and traffic per architecture |
| `rq3b_compute_traffic_chart` | The same, as a figure |
| `rq3_anomaly_validity_table`, `anomaly_validity.csv` | Validity check: point and episode precision, recall and F1, flag rate, chance baseline, zero-episode counts |

## Measured

Over 200 device-runs per row.

| `TIME_SCALE` / interval | Flag rate | Precision | Recall | Point F1 | Episode F1 | Normal rows outside the training range |
|---|---|---|---|---|---|---|
| 60 / 5 s | 0.718 | 0.020 | 0.747 | 0.039 | 0.113 | 88.6 % |
| 360 / 5 s | 0.088 | 0.025 | 0.112 | 0.040 | 0.044 | 22.6 % |
| 60 / 1 s | 0.522 | 0.028 | 0.692 | 0.054 | 0.059 | 74.9 % |
| 360 / 1 s | 0.506 | 0.022 | 0.524 | 0.042 | 0.068 | 74.5 % |

F1 stays close to what chance gives at the same flag rate. A detector that flags at random has precision equal to the labelled share, about 0.02, and recall equal to its flag rate, which gives F1 of about 0.037, 0.032, 0.041 and 0.041 for these rows, computed from the rounded values above. The measured point F1 is at most 0.013 above that.

## Why F1 is about 0.04

The Isolation Forest scores absolute levels with no temporal context, and the 120-sample window often misses the daily cycle. Two things follow:

- Normal readings fall outside the range seen in training, so many are flagged. The last column of the table shows how often.
- `stuck` and `drift` are temporal anomalies that stay inside the normal range, so a score of the absolute level does not separate them.

## Ruled out

| Candidate | Check | Result |
|---|---|---|
| Labels | Whether anomaly outputs scored their own reading | 289/289 did |
| Scaling | Flags compared at 5 s | Identical flags |
| Training on anomalous data | Training on clean data | F1 moves only from 0.040 to 0.044 |

## Few episodes

About 1.85 episodes are scored per 10-device run at 5 s. None are scored in 14 of 100 runs, and none in the pilot at 5 s. Episode metrics of one run therefore rest on very few events. A run without a scored episode has undefined episode metrics, not F1 0.

## Consequence for the thesis

F1 is a validity check of the setup, not a measure of the architectures. The architecture comparison rests on inference time, CPU, memory and traffic.
