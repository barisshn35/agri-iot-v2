# nodewatch

Heartbeat watcher for the field hub. Nodes send `raw/agri/status/<node>` every 10 s. After `NODEWATCH_MISSED` missed heartbeats nodewatch publishes `node_lost` on `agri/status/nodewatch`, and at the next heartbeat `node_back`. It runs in all three modes on the hub (`placement.tsv`) and needs no volume: its state starts over with the stack.

It reads the raw topic because that stays local in every placement. In `cloud` the gateway sends `agri/status/<node>` to the Cloud broker, where a loss of the WAN would look like a loss of the node.

## Message

Topic `agri/status/nodewatch`, QoS 1, schema `status`:

```json
{"node":"nodewatch","ts":1790000000.125,"wan_state":"up","queue_len":0,"event":"node_lost","target":"n2"}
```

| Field | Meaning |
|---|---|
| `ts` | Detection time on the hub clock, so the detection time of a fault is `ts` minus the fault start |
| `wan_state` | Always `up`. The contract requires it and nodewatch has no WAN knowledge. An event can only leave over a working broker link |
| `queue_len` | Events waiting to be sent |
| `event`, `target` | `node_lost` or `node_back`, node name |

## Rules

| Case | Behaviour |
|---|---|
| Lost | No valid heartbeat for `NODEWATCH_INTERVAL_S` × `NODEWATCH_MISSED`, by arrival time on a monotonic clock, so a wrong node clock changes nothing. One event per loss |
| Back | First valid heartbeat of a lost node, one event |
| Start | A listed node counts from the start time. A heartbeat inside the limit gives no event. A node that never appears gets `node_lost`, then `node_back` when it appears |
| Broker link down | Nothing is counted, because heartbeats cannot arrive. After reconnecting every node gets the full limit again, so a node that died during the gap is reported that much later |
| Publish fails | The event waits in memory with its original `ts`, at most 256, and goes out in order |
| Invalid message | Bad JSON, schema failure, `node` different from the topic, a message with `event`, a node not in `NODEWATCH_TARGETS`: not a heartbeat, counted |

The MQTT session is clean on purpose. A persistent session would replay queued heartbeats after a restart and hide a lost node.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `MQTT_HOST` | required | Hub broker |
| `MQTT_PORT` | 1883 | |
| `MQTT_USER`, `MQTT_PASSWORD` | none | User `nodewatch`, role `nodewatch` |
| `MQTT_TLS`, `MQTT_CA_FILE`, `MQTT_KEEPALIVE_S` | off, none, 15 | |
| `NODE_ID` | `hub` | MQTT client id `nodewatch-<NODE_ID>` |
| `NODEWATCH_TARGETS` | `n1,n2` | Nodes to watch |
| `NODEWATCH_INTERVAL_S` | 10 | Heartbeat interval, the firmware value |
| `NODEWATCH_MISSED` | 3 | Missed heartbeats before `node_lost`, 30 s with the defaults |
| `METRICS_PORT` | 9112 | 0 disables |
| `LOG_LEVEL` | `info` | |

Invalid values stop the service with exit code 2.

## Metrics

| Metric | Meaning |
|---|---|
| `nodewatch_node_up{target}` | 1 after a heartbeat, 0 before the first one and while lost. `monitor/prometheus/rules/agri.yml` raises `FieldHeartbeatLost` on 0 |
| `nodewatch_last_seen_timestamp_seconds{target}` | Hub time of the last heartbeat, 0 before the first |
| `nodewatch_heartbeats_total{target}` | Valid heartbeats |
| `nodewatch_events_total{event,target}` | Events raised |
| `nodewatch_ignored_messages_total{reason}` | Messages that did not count |
| `nodewatch_link_up` | Broker link |

## Image

```
docker build -f services/nodewatch/Dockerfile -t agri-iot/nodewatch:0.1.0 services
```

## Tests

Linux: `python3.12 tools/run_tests.py services/nodewatch`

Windows: `py -3.12 tools\run_tests.py services/nodewatch`

The tests use `FakeBroker` and a fake clock.
