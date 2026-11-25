# Message contract

JSON Schema files live in `services/common/agri_common/schemas/`. `agri_common.schema` validates against them. Every service, the firmware tests and the panel use the same files.

Timestamps are epoch seconds (float, UTC, millisecond resolution). Every message carries `msg_id` unless the table says otherwise. MQTT QoS is 1 for all of them.

| Topic | Required fields | Optional fields |
|---|---|---|
| `agri/sensors/<device_id>` | `device_id, arch, ts, source, msg_id`, and at least one measurement | Measurements: `soil_moisture, temp_c, humidity, soil_moisture_30, soil_temp_c, pressure_hpa, lux, rain`; status: `sensor_faults`; stimulus (N1 only): `stimulus, probe_moisture, probe_raw, probe_raw_30` |
| `agri/actuator/<device_id>` | `device_id, arch, ts, action, reason, decision_ms, msg_id` | |
| `agri/anomaly/<device_id>` | `device_id, arch, ts, score, is_anomaly, msg_id` | |
| `agri/power/<device_id>` | `device_id, ts, arch, tls, current_ma, voltage_v, power_mw, msg_id` | |
| `agri/status/<node>` | `node, ts, wan_state, queue_len` | heartbeat: `uptime_s, buffer_len, wifi_rssi`; field node heartbeat: `arch, tls, cfg`; nodewatch and field node link loss: `event, target` |
| `agri/results/<arch>` | `msg_id, arch, profile, devices, t_sensor, t_decision, t_actuator` | |
| `agri/cmd/<device_id>` | `action, ts, msg_id` | |

Value sets: `arch` is `edge`, `fog` or `cloud`. `source` is `esp32` or `virtual`. `action` is `open` or `close`. `wan_state` is `up` or `down`. `event` is `node_lost`, `node_back` or `link_lost`. `tls` is a boolean. `reason` is free text, at most 64 characters; devices use `threshold`. Unknown fields are rejected. Numeric ranges are in the schema files. Timestamps are floored to milliseconds, which keeps them ordered on one clock.

The `ts` of a command is `t_decision`. Delivery is at least once, so every receiver drops repeats by `msg_id`. A reading is never rejected for being old: store-and-forward replays them after an outage. The hold time of the rule is measured between reading timestamps.

## Field node configuration and stimulus

The field hub publishes the configuration of each node as a retained message on `field/config/<device>`, outside `agri/...` and `raw/...`, so the gateway does not route it and no schema file covers it. `firmware/README.md` describes the format and the checks on the node. The node answers in its heartbeat with `arch`, `tls` and `cfg` (12 lower-case hex digits); all three are optional, the virtual devices and the services send none.

With the stimulus on, an N1 reading carries `"stimulus":true` and `soil_moisture` is the value fed to the rule, not a measurement. `probe_moisture` (0 to 100), `probe_raw` and `probe_raw_30` (0 to 4095, integers) are then the probe. These four fields are not measurements: they never satisfy the "at least one measurement" rule, and a reading without the stimulus does not carry them.

A field node that loses the broker sends `"event":"link_lost","target":"hub"` on its own status topic, with the moment of the loss as `ts`, after the reconnect. nodewatch ignores status messages with an `event`.

## Upstream sync

With `UPSTREAM_SYNC=on` in the `edge` and `fog` placements, the decision service also publishes `sync/event/<device_id>` and `sync/summary/<device_id>`. They do not use the schema files: the receiver checks `kind`, `device_id` and `sync_id` and drops repeats by `sync_id`. Formats and examples are in `docs/upstream-sync.md`.

## Fields per device kind

A device sends only what it measures. A missing field means not measured: it is never `null`, and no receiver fills it with 0 or any other default.

| Device kind | `source` | Fields sent |
|---|---|---|
| Virtual sensor | `virtual` | `soil_moisture, temp_c, humidity` |
| N1, firmware role `field` | `esp32` | `soil_moisture, soil_moisture_30, soil_temp_c` |
| N2, firmware role `climate` | `esp32` | `temp_c, humidity, pressure_hpa, lux`, and `rain` only with a rain sensor fitted |

A failed sensor on N1 or N2 leaves its field out, and the rest of the reading is still sent. A reading with no measurement is invalid.

`sensor_faults` names the failed sensors of a reading: an array of unique measurement field names from the table above, at least one, and absent when nothing failed. An unknown name is invalid. A field named in `sensor_faults` must not also carry a value, and the schema rejects a reading that does both. `sensor_faults` is not a measurement, so a reading with `sensor_faults` and no measurement is invalid. A missing field without an entry in `sensor_faults` means not measured. Only the firmware sets it, and a gateway passes it through unchanged.

The decision service runs the rule only on a reading with `soil_moisture`. The Isolation Forest uses the fields each device sends and ignores `sensor_faults`, see `services/decision/README.md`.

## Command, confirmation and result

1. The decision service evaluates a reading from `agri/sensors/<device_id>`. A state change produces `agri/cmd/<device_id>`. Its `msg_id` is the `msg_id` of the reading that caused it, so one reading maps to one result record.
2. The device acts and publishes `agri/actuator/<device_id>`. There is no separate acknowledgement topic: this message is the confirmation. It repeats the command `msg_id`, and its `ts` is `t_actuator`.
3. The decision service matches the confirmation by `device_id`, `action` and `msg_id`, then publishes `agri/results/<arch>` with `t_sensor` (reading `ts`), `t_decision` (when the rule finished) and `t_actuator`.
4. A device can change its pump state by itself, for a lost connection, the maximum run time or missing flow. It then publishes `agri/actuator/<device_id>` with its own `msg_id` (`<id>.link_lost`, `.max_run`, `.no_flow`). No result is produced, and the decision service follows the reported state, so irrigation can resume after the hold time.
5. Without a confirmation before `ACK_TIMEOUT_S`, the service increments `decision_ack_timeouts_total` and publishes no result.

## Raw prefix

With a gateway, devices never publish to `agri/...`. They use a raw prefix:

| Installation | Prefix |
|---|---|
| Virtual testbed | `raw/agri/<EDGE_ID>`, one per Edge VM |
| Field hub | `raw/agri` |

Below the prefix the shape is the same: `<prefix>/sensors/<device_id>`, `<prefix>/actuator/<device_id>`, `<prefix>/power/<device_id>`, `<prefix>/status/<node>`, and for the downlink `<prefix>/cmd/<device_id>`. The gateway validates, rewrites to `agri/...` and routes according to `docs/placement.md`. Commands travel the other way.
