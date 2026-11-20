# decision

Decision service: threshold irrigation rule plus Isolation Forest anomaly detection. One image for all placements. `infra/compose/placement.tsv` decides which instance runs; this service has one broker, `MQTT_HOST`, and does not relay anything between tiers.

## Flow

1. A valid reading on `agri/sensors/<device_id>` is accepted once per `(device_id, msg_id)`.
2. The rule runs, if the reading has `soil_moisture`. A reading without it gives no decision and leaves the valve state as it is. A state change publishes `agri/cmd/<device_id>` with the `msg_id` of the reading.
3. The confirmation on `agri/actuator/<device_id>` is matched by device, action and `msg_id`. One `agri/results/<PLACEMENT>` record follows.
4. Without a confirmation in `ACK_TIMEOUT_S`: `decision_ack_timeouts_total` goes up, no result is published, and the valve state returns to what it was, so a later reading can issue the command again. A confirmation arriving after the timeout is ignored.
5. Each reading is scored by the device's Isolation Forest once a model exists, and `agri/anomaly/<device_id>` carries the score with the `msg_id` of the reading. Scoring runs after the command is published and never changes it.

## Rule

Soil moisture below 30 % opens, above 45 % closes, at least 60 s open and closed. These values are fixed in code, not configurable, so the three placements cannot differ. `services/common/agri_common/testdata/rule_vectors.json` is run here and by the firmware.

The hold time is measured between reading timestamps. The same readings give the same decisions in every placement and after a store-and-forward replay, whatever the network did to their arrival time. Readings are never rejected for being old: a reading drained after a 10 minute outage still reaches the rule.

## Anomaly detection

Per device: window 120 samples, first training at 60, retraining every 60 new samples, contamination 0.02, 100 trees, seed 42. There is no output before the first training. `score` is the scikit-learn `decision_function`; `is_anomaly` is `score < 0`. Features: `soil_moisture`, `temp_c`, `humidity`, `soil_temp_c` and the soil change since the previous reading.

The model uses only the fields a device sends. Nothing is imputed. N1 has `soil_moisture`, the soil change and `soil_temp_c`, N2 has `temp_c` and `humidity`, and a virtual sensor has `soil_moisture`, `temp_c`, `humidity` and the soil change, because it never sends `soil_temp_c`. A reading with none of the four measurements is not scored and does not touch the window. If the set of these fields changes on a device, for example when a sensor fails or when N1 sends its first reading after a boot without `soil_temp_c`, its window and model start again from that reading, so there is no output until the next first training. `sensor_faults` is not a feature and does not change the decision.

Scoring is slow compared with the rule. When its queue is full the reading is decided but not scored, and `decision_anomaly_dropped_total` counts it. On a 0.25 CPU container this is an expected result under load, not a fault.

## Anomaly mode

`ANOMALY_MODE` sets where scoring and training run:

- `thread` (default): a worker thread in the decision process, as before.
- `process`: a child process started with `multiprocessing` `spawn`. Only the child imports scikit-learn and numpy. Readings go to it through a queue of `ANOMALY_QUEUE_SIZE`; a full queue drops the reading and counts it in `decision_anomaly_dropped_total`, as in `thread`. Scores, `no_model`, inference and training times come back through a result queue, and a thread of the main process publishes `agri/anomaly/<device_id>`, the sync event and the metrics exactly as `thread` does. The MQTT client stays in the main process. `decision_inference_seconds` is still the `decision_function` time, measured in the child.

In `process` the main process and the child do not share the GIL, so scoring cannot hold back the network thread that writes the command. On SIGTERM the child is asked to stop, then terminated after 5 s and reaped. If the child dies, the service logs the reason and exits with code 1 instead of running on without scoring.

Memory, measured in CI (`.github/workflows/decision-memory.yml`) in a Linux container with the Edge limits, `cpus 0.25` and 256m, under 50 devices at 10 readings/s for 650 s (100 trainings, 3500 scored readings, no drops): cgroup `memory.peak` 156.5 MB in `thread` and 185.5 MB in `process` (main process RSS 42 MB, child 180 MB, shared pages counted in both), without OOM. Both modes run with the default 256m. The Edge compose file still takes `DECISION_MEM_LIMIT` (default `256m`) for a manual change.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PLACEMENT` | required | `edge`, `fog` or `cloud` |
| `MQTT_HOST` | required | The broker this service talks to |
| `MQTT_PORT` | 1883, 8883 with TLS | |
| `MQTT_USER`, `MQTT_PASSWORD` | none | Set together |
| `MQTT_TLS` | `off` | |
| `MQTT_CA_FILE` | system store | |
| `MQTT_KEEPALIVE_S` | 15 | |
| `EDGE_ID` | none | Default for `NODE_ID` and `DEVICE_FILTER` |
| `NODE_ID` | `EDGE_ID`, else `PLACEMENT` | MQTT client id `decision-<NODE_ID>` and status node `decision-<NODE_ID>`. Must be stable and unique |
| `DEVICE_FILTER` | `vs-<EDGE_ID>-*`, else `*` | Comma separated patterns |
| `ACK_TIMEOUT_S` | 30 | Wait for the confirmation |
| `NET_PROFILE` | `clear` | `profile` in results; `bad` becomes `poor` |
| `EXPERIMENT_DEVICES` | 0 | `devices` in results; 0 means devices seen so far |
| `DECISION_STORE_AND_FORWARD` | `on` | `on` or `off` |
| `UPSTREAM_SYNC` | `off` | `on` publishes events and summaries on `sync/event/<device_id>` and `sync/summary/<device_id>`, only in `edge` and `fog`. See `docs/upstream-sync.md` |
| `SYNC_SUMMARY_S` | 60 | Summary window in seconds |
| `DEDUP_SIZE` | 100000 | Remembered `(device_id, msg_id)` pairs |
| `ANOMALY_QUEUE_SIZE` | 1000 | Readings waiting for scoring |
| `ANOMALY_MODE` | `thread` | `thread` or `process`, see "Anomaly mode" |
| `METRICS_PORT` | 9108 | 0 disables |
| `LOG_LEVEL` | `info` | |
| `SF_*` | | See `services/sfqueue/README.md`. The image sets `SF_DB_PATH=/data/sf-decision.db` |

Invalid values stop the service with exit code 2. A dead scoring process in `ANOMALY_MODE=process` stops it with exit code 1.

## Metrics

`decision_info{placement,store_and_forward}`, `decision_ack_timeouts_total`, `decision_messages_total{kind,result}`, `decision_commands_total{action}`, `decision_results_total`, `decision_outputs_total{kind,outcome}`, `decision_anomalies_total`, `decision_anomaly_dropped_total`, `decision_latency_seconds`, `decision_processing_seconds`, `decision_e2e_seconds`, `decision_inference_seconds`, `decision_training_seconds`, `decision_pending_confirmations`, `decision_anomaly_queue`, and the `sf_*` set. With upstream sync active also `sync_info{role="producer",upstream_sync,summary_s}`, `sync_produced_messages_total{kind}` and `sync_handoff_messages_total{kind,outcome}`; with it off these are not registered. With `ANOMALY_MODE=process` also `decision_anomaly_mode{mode="process"}`; in `thread` it is not registered, so the metric output of `thread` is unchanged.

## Image

```
docker build -f services/decision/Dockerfile -t agri-iot/decision:0.1.0 services
```

## Tests

Linux: `python3.12 tools/run_tests.py services/decision`

Windows: `py -3.12 tools\run_tests.py services/decision`
