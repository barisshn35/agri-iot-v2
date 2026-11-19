# Upstream sync

`UPSTREAM_SYNC=on|off`, default `off`. With `off` the services send exactly what they sent before: same topics, same payloads, same metric families, nothing on the WAN in the `edge` and `fog` placements. With `on`, in the `edge` and `fog` placements, the decision service sends events and per-device summaries to the Cloud broker, which keeps them as the archive of the thesis plan: in `edge` the Fog VM holds summary and log on its broker and the Cloud the archive, in `fog` the Cloud holds archive and summary. Raw readings are never sent upstream.

In the `cloud` placement the setting has no effect: the decision runs in the cloud and every reading and result is already there. The decision service starts no sync there and the Fog gateway forwards nothing.

## Path

Edge VMs have only mgmt-net and field-net (`infra/netplan/templates/edge.yaml.tmpl`) and no route to wan-b, so they cannot reach the Cloud broker without the management network. The Fog gateway already holds the only experiment-network connection to the Cloud broker, `10.10.3.1:8883` over wan-a, the router and wan-b, with its store-and-forward queue. Sync uses that path in both placements:

```
edge placement
  Edge VM: decision ──field-net──▶ Fog broker sync/{event,summary}/<device_id>
  Fog VM:  gateway (role sync_forward) ──sync queue, TLS──▶ wan-a ─▶ router ─▶ wan-b ─▶ Cloud broker 10.10.3.1:8883

fog placement
  Fog VM:  decision ──▶ Fog broker sync/{event,summary}/<device_id>
  Fog VM:  gateway (role route, also forwards sync) ──sync queue, TLS──▶ wan-a ─▶ router ─▶ wan-b ─▶ Cloud broker 10.10.3.1:8883
```

The router counters `agri_wan_*_bytes_total{iface="wan-a"|"wan-b"}` therefore see the sync traffic. Nothing uses mgmt-net; the orchestrator only reads the Cloud broker over mgmt-net, as it already does.

In the `edge` placement the Fog VM normally runs no gateway. With `UPSTREAM_SYNC=on`, `infra/compose/placement-sync.tsv` adds `gateway` on the Fog VM, and the gateway, seeing `PLACEMENT=edge` with `SYNC_FORWARD=on`, runs as a forwarder only: it subscribes no raw topics and no commands. The Edge gateways and the Edge decision services do not change their decision path.

## Topics

| Topic | Publisher | Receiver |
|---|---|---|
| `sync/event/<device_id>` | Decision service at the decision point, on the Fog broker | Fog gateway, then the Cloud broker |
| `sync/summary/<device_id>` | Same | Same |

The prefix `sync/` never mixes with `agri/` or `raw/`. The topic is the same on the Fog and the Cloud broker; the Fog gateway forwards the payload unchanged.

| Broker | Role | Grant |
|---|---|---|
| Fog | `decision` | Write `sync/event/+`, `sync/summary/+` |
| Fog | `gateway` | Read `sync/event/+`, `sync/summary/+` |
| Cloud | `gateway` (user `gateway-fog`) | Write `sync/event/+`, `sync/summary/+` |
| Cloud | `monitor` (users `monitor`, `orchestrator`) | Read `sync/event/+`, `sync/summary/+` |

The grants are in `broker/roles/<tier>/<role>.acl`. The forwarder connects to the Cloud broker as `gateway-fog` with client id `gateway-fog-sync`, next to `gateway-fog-up` of the `cloud` placement, so no new user or password is needed.

## Messages

JSON, QoS 1, keys sorted. `sync_id` is unique and stable, so a receiver drops repeats by it (delivery is at least once, as for every other output). `msg_id` is the `msg_id` of the reading the event belongs to.

| Kind | `sync_id` | Sent |
|---|---|---|
| Result event | `result.<msg_id>` | With every result record, one per actuation |
| Anomaly event | `anomaly.<msg_id>` | With every anomaly record that has `is_anomaly: true` |
| Summary | `summary.<node>.<device_id>.<window_start>` | Per device, after each closed window that had at least one reading |

An id longer than 128 characters is replaced by `h.<sha256>` of the same text.

Result event, from the existing result record plus `device_id`, `action` and `node`:

```json
{"action":"open","arch":"edge","device_id":"vs-edge1-0007","devices":100,"event":"result","kind":"event","msg_id":"latency-edge-rural-n100-i5-sy1-k00.vs-edge1-0007.42","node":"edge1","profile":"rural","sync_id":"result.latency-edge-rural-n100-i5-sy1-k00.vs-edge1-0007.42","t_actuator":1794300012.391,"t_decision":1794300012.352,"t_sensor":1794300012.345}
```

Anomaly event, from the existing anomaly record plus `t_sensor` of the reading and `node`:

```json
{"arch":"edge","device_id":"vs-edge1-0007","event":"anomaly","is_anomaly":true,"kind":"event","msg_id":"latency-edge-rural-n100-i5-sy1-k00.vs-edge1-0007.43","node":"edge1","score":-0.083,"sync_id":"anomaly.latency-edge-rural-n100-i5-sy1-k00.vs-edge1-0007.43","t_sensor":1794300012.998,"ts":1794300013.02}
```

Summary:

```json
{"actuator_state":"open","anomalies":1,"arch":"edge","count":2,"device_id":"vs-edge1-0007","fields":{"humidity":{"count":2,"max":58.0,"mean":57.75,"min":57.5},"soil_moisture":{"count":2,"max":31.2,"mean":30.5,"min":29.8},"temp_c":{"count":2,"max":21.6,"mean":21.5,"min":21.4}},"kind":"summary","node":"edge1","sync_id":"summary.edge1.vs-edge1-0007.1794300000","window_end":1794300060.0,"window_start":1794300000.0}
```

Summary rules:

- Windows are `SYNC_SUMMARY_S` seconds of the decision service's wall clock, aligned to multiples of `SYNC_SUMMARY_S` since the epoch. A reading belongs to the window in which it arrives.
- `count` is the number of accepted readings (duplicates, filtered and wrong-arch readings are not counted). `fields` has `count`, `min`, `mean` and `max` for every numeric measurement present in at least one reading of the window: `soil_moisture`, `temp_c`, `humidity`, `soil_moisture_30`, `soil_temp_c`, `pressure_hpa`, `lux`, `rain`.
- `anomalies` counts readings of the device flagged by the Isolation Forest while the window was open.
- `actuator_state` is the last confirmed valve state of the device by confirmation timestamp, `open` or `closed`, or `null` before the first confirmation. It carries over across windows.
- A device without readings in a window gets no summary for it, not even an empty one, so a silent device shows up as missing summaries.
- A window is sent at the first one-second tick after it closes. A window still open when the service stops is not sent, so the last partial window of a run never reaches the cloud.

## Id lengths

The `RUN_ID` limit is 48 characters (`experiments/agri_exp/matrix.py`, `services/vsensors`); the longest run id of `sync.yml` has 42 (`outage-edge-rural-n100-i5-o600-sf0-sy1-k02`). Every other limit is longer than what a 48-character run id produces:

| Where | Limit | Longest value from a 48-character run id |
|---|---|---|
| `msg_id` of readings, commands, results, anomalies (`agri_common/schema.py`, `schemas/*.json`, checked by the gateway, decision and vsensors) | 128 | `<run_id>.<device_id>.<seq>`: 48 + 1 + 13 (`vs-edge1-0500`) + 1 + seq, 69 with a six-digit seq |
| `device_id` (`ID_PATTERN`) | 64 | not built from the run id |
| `sync_id` of an event | 128, longer ids are replaced by `h.<sha256>` | `anomaly.<msg_id>`, 77 with the value above |
| ESP32 firmware (`MSG_ID_CAPACITY` 129, `PAYLOAD_CAPACITY` 512) | 128 | The field nodes build their own `msg_id` (`n1.<boot>.<epoch_ms>.<seq>`) and never carry a run id; commands to them reuse those ids |
| Analysis (`analysis/load.py`) | none, ids are read as text | |
| Monitor run folder names (`monitor/app/campaign.py`, `comparison.py`) | 128 | the run folder, named after the run id |

`services/gateway/tests/test_long_ids.py` pushes a reading, a command and a sync event with the longest `sync.yml` run id and with a 48-character run id through the gateway in the `edge` and `fog` placements.

## Store-and-forward

The decision service hands sync messages to the Fog broker through its own queue, like its other outputs; that link is local and does not cross the WAN. The Fog gateway forwards them to the Cloud broker through a second `sfqueue.StoreAndForward` with its own SQLite file (`SYNC_SF_DB_PATH`, default `sync-gateway.db` next to `SF_DB_PATH`), its own MQTT connection and no status messages. It follows the run's store-and-forward setting through `GATEWAY_PUBLISHER`:

| Run setting | Gateway | Sync while the Cloud link is down |
|---|---|---|
| `store_forward: true` | `GATEWAY_PUBLISHER=sf_queue` | Buffered on disk, drained in order when the link is back |
| `store_forward: false` | `GATEWAY_PUBLISHER=direct` | Dropped and counted in `sync_lost_messages_total` |

## Settings

| Variable | Default | Service | Meaning |
|---|---|---|---|
| `UPSTREAM_SYNC` | `off` | decision, gateway | `on` turns sync on in the `edge` and `fog` placements |
| `SYNC_SUMMARY_S` | `60` | decision | Summary window in seconds, 1 to 86400 |
| `SYNC_FORWARD` | `off`; `on` in the Fog compose file | gateway | This gateway is the forwarder. With `PLACEMENT=edge` it forwards only |
| `SYNC_SF_DB_PATH` | `sync-gateway.db` in the folder of `SF_DB_PATH` | gateway | File of the sync queue |

The sync queue takes `SF_MAX_MESSAGES`, `SF_DRAIN_RATE`, `SF_MAX_INFLIGHT`, `SF_INFLIGHT_TIMEOUT_S` and `SF_SQLITE_SYNC` from the gateway's settings. The forwarder connects with the `UPSTREAM_MQTT_*` settings already in the Fog compose file.

`switch-placement.sh` takes `--set UPSTREAM_SYNC=on|off` and `--set SYNC_SUMMARY_S=<s>`. Any other value of `UPSTREAM_SYNC` is refused with exit 2.

## Metrics

Registered only when sync is active, so a service with `UPSTREAM_SYNC=off` exports exactly the metric families it exported before.

| Metric | Service | Meaning |
|---|---|---|
| `sync_info{role,upstream_sync,summary_s}` | decision (`role="producer"`), gateway (`role="forwarder"`, `summary_s="-"`) | Value 1, the effective setting |
| `sync_produced_messages_total{kind}` | decision | Sync messages produced, `kind` is `event` or `summary` |
| `sync_handoff_messages_total{kind,outcome}` | decision | Handed to the Fog broker; `outcome` as in `decision_outputs_total` |
| `sync_received_messages_total{kind}` | gateway | Received from the Fog broker |
| `sync_invalid_messages_total{reason}` | gateway | Rejected: `bad_topic`, `bad_json`, `not_object`, `missing_field`, `id_mismatch`, `too_large` |
| `sync_deduplicated_messages_total{kind}` | gateway | Repeats dropped by `sync_id` |
| `sync_forwarded_messages_total{kind,outcome}` | gateway | `sent` directly, `queued` (buffered) or `lost` |
| `sync_queue_length`, `sync_oldest_message_age_seconds`, `sync_store_enabled`, `sync_link_up` | gateway | Sync queue state, same meaning as the `sf_*` gauges |
| `sync_published_messages_total{path}`, `sync_drained_messages_total` | gateway | Sent directly or drained from the queue |
| `sync_lost_messages_total`, `sync_dropped_messages_total` | gateway | Lost while offline without store-and-forward, discarded because the queue was full |
| `sync_drain_seconds`, `sync_drains_total` | gateway | Last drain time, link back to queue empty, and the number of drains |

Produced is `sync_produced_messages_total`. Sent is `sync_published_messages_total{path="direct"}` plus `sync_drained_messages_total`. Buffered is `sync_forwarded_messages_total{outcome="queued"}`. Dropped is `sync_lost_messages_total` plus `sync_dropped_messages_total`. The orchestrator stores all of them in `service_metrics.csv`.

## Measurement

The matrix factor `sync` (default `false`) sets `UPSTREAM_SYNC` for a run, and `-sy1` marks the run id. `experiments/matrices/sync.yml` pairs with `full.yml`; see `experiments/README.md`, section "Upstream sync campaign".
