# vsensors

Virtual sensor fleet. N devices share one asyncio scheduler, one heap and one MQTT connection. Each device reads on its own schedule, publishes on `raw/agri/<EDGE_ID>/sensors/<device_id>`, follows `raw/agri/<EDGE_ID>/cmd/<device_id>` and confirms on `raw/agri/<EDGE_ID>/actuator/<device_id>`. All at QoS 1.

## Data modes

`VSENSORS_MODE`:

| Mode | Source | Reacts to commands |
|---|---|---|
| `synthetic` | Daily cycle of temperature and humidity, slow weather drift, soil drying curve, rise while the valve is open, sensor noise | Yes |
| `dataset` | USDA NRCS SCAN hourly station file at `DATASET_PATH`, limited to `SCAN_START`..`SCAN_END`, one offset and bias per device | No, recorded data |
| `replay` | ESP32 log at `REPLAY_PATH`, optionally one `REPLAY_DEVICE` | No, recorded data |

All random streams derive from `SEED` and the device id. Values depend on the seed and the tick index, not on timing, and a reading's timing is reproducible on the fake clock.

Fetch a SCAN file before the run. The station and dates come from `SCAN_STATION`, `SCAN_START`, `SCAN_END`, or from flags:

```
python -m vsensors.download_dataset --station 2057:AL --start 2025-06-01 --end 2025-08-31 --out /data/scan.csv
```

SCAN data is produced by the US federal government and is in the public domain. Cite as: USDA Natural Resources Conservation Service, Soil Climate Analysis Network (SCAN), station, period, National Water and Climate Center, access date. Record station, period and access date for every dataset used in the thesis. No data file is committed.

## Identifiers

Device: `vs-<EDGE_ID>-<nnnn>`. Reading `msg_id`: `<RUN_ID>.<device_id>.<seq>`. `seq` starts at 0 per device. The reading `ts` is the device clock floored to milliseconds.

## Anomaly injection

`ANOMALY_RATE` is the expected fraction of anomalous readings. Episodes are `spike` (one reading), `stuck` (5 to 15 readings) and `drift` (10 to 30 readings), each on one of `soil_moisture`, `temp_c`, `humidity`. Anomalies use their own random stream, so unaffected readings are identical to a run without anomalies.

## labels.csv

Written to `LABELS_PATH`, truncated at start, one row per anomalous reading that was published. Columns, in this order:

```
run_id,device_id,ts,seq,kind,field,episode
```

Join to readings on `device_id` and `ts`, or on `msg_id`, which is `<run_id>.<device_id>.<seq>`. `field` uses the message field names. The file is flushed every 200 rows and on a clean stop (SIGTERM), so stop the container with enough grace time.

## Confirmation

A command is applied once per `msg_id`. A repeated delivery sends the same confirmation bytes again and does not act again. `ts` is the device clock after actuation, `reason` is `threshold`, and `decision_ms` is the command `ts` minus the `ts` of the reading with that `msg_id`, or 0 when that reading is no longer among the last 16 of the device. `t_decision - t_sensor` in the result record is the authoritative value.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PLACEMENT` | required | `arch` in messages |
| `EDGE_ID` | required | Device ids and raw prefix |
| `MQTT_HOST` | required | Fog broker |
| `MQTT_PORT`, `MQTT_USER`, `MQTT_PASSWORD`, `MQTT_TLS`, `MQTT_CA_FILE`, `MQTT_KEEPALIVE_S` | 1883, none, none, `off`, system store, 15 | |
| `DEVICES` | 10 | Fleet size |
| `SENSOR_INTERVAL_S` | 5 | 1 to 5 s |
| `VSENSORS_MODE` | `synthetic` | |
| `SEED` | 42 | |
| `ANOMALY_RATE` | 0 | Below 1 |
| `DURATION_S` | 0 | 0 runs until SIGTERM |
| `RUN_ID` | `<EDGE_ID>-<UTC time>` | Letters, digits, `_`, `:`, `-`, at most 40 |
| `TIME_SCALE` | 60, `replay` 1 | Simulated seconds per real second |
| `SIM_START_HOUR` | 6 | |
| `JITTER`, `RATE_SKEW` | 0.05, 0.02 | Fractions of the interval |
| `DATASET_PATH` | `scan.csv`, image `/data/scan.csv` | |
| `SCAN_STATION`, `SCAN_START`, `SCAN_END` | none | `<id>:<state>`, `YYYY-MM-DD` |
| `REPLAY_PATH`, `REPLAY_DEVICE` | `esp32.csv`, image `/data/esp32.csv`; none | |
| `LABELS_PATH` | `labels.csv`, image `/data/labels.csv` | Empty value uses the default |
| `ACK_DELAY_MS` | 0 | Simulated actuation time |
| `METRICS_PORT` | 9109 | 0 disables |
| `LOG_LEVEL` | `info` | |

Invalid values stop the service with exit code 2. On exit the fleet prints a one-line JSON summary.

## Metrics

`vs_messages_published_total`, `vs_publish_errors_total`, `vs_payload_bytes_total`, `vs_skipped_ticks_total`, `vs_commands_received_total`, `vs_commands_ignored_total`, `vs_commands_duplicate_total`, `vs_confirmations_published_total`, `vs_anomalies_injected_total{kind}`, `vs_schedule_lag_seconds`, `vs_devices`, `vs_target_rate_messages`.

## Image

```
docker build -f services/vsensors/Dockerfile -t agri-iot/vsensors:0.1.0 services
```

## Tests

Linux: `python3.12 tools/run_tests.py services/vsensors`

Windows: `py -3.12 tools\run_tests.py services/vsensors`
