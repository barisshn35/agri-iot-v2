# sfqueue

Store-and-forward publishing on a SQLite WAL queue. Used by `services/gateway` and `services/decision`.

| Behaviour | Detail |
|---|---|
| Direct path | Link up and queue empty: the message goes straight to the broker |
| Queued path | Link down, or a backlog exists: the row is committed to SQLite before `publish` returns |
| Ordering | Oldest first. While a backlog exists new messages join its tail, so the broker sees creation order |
| Delivery | QoS 1. A row is deleted only on PUBACK and sent again after `SF_INFLIGHT_TIMEOUT_S`. This is at least once; receivers drop repeats by `msg_id` |
| Size limit | `SF_MAX_MESSAGES`; when full the oldest row is dropped and counted |
| Restart | Rows survive a killed process and drain on the next start |
| Off (`enabled=False`) | No database file. Link up: direct. Link down: the message is lost and counted |

`SF_DRAIN_RATE` also limits live traffic while a backlog exists, so it has to stay above the fleet rate or the queue never empties. The default of 2000 messages per second covers 1000 devices at one reading per second.

An outage is noticed when the link drops, which takes up to the MQTT keepalive on a silent network failure. During that window paho holds QoS 1 messages in memory and sends them after reconnecting, in both on and off modes. This window is bounded by `MQTT_KEEPALIVE_S`.

The database is not cleared between runs by design. The orchestrator clears the volume at the start of a run.

## Metrics

Registered into the registry the service passes in.

| Metric | Meaning |
|---|---|
| `sf_store_enabled` | 1 on, 0 off |
| `sf_queue_length` | Rows in the queue, unacknowledged ones included |
| `sf_dropped_messages_total` | Rows discarded because the queue was full |
| `sf_lost_messages_total` | Messages lost while offline in off mode |
| `sf_drain_seconds` | Gauge: link back up to queue empty, for the last completed drain |
| `sf_drains_total` | Completed drains |
| `sf_drained_messages_total` | Queued messages acknowledged |
| `sf_published_messages_total{path}` | `direct` or `queued` |
| `sf_oldest_message_age_seconds` | Age of the oldest row |
| `sf_link_up` | 1 when the broker link is up |

A second queue in the same process passes `metric_prefix`, for example `sync`, and gets the same set as `sync_queue_length`, `sync_drain_seconds` and so on. `status=False` turns off its status messages. The gateway's sync forwarder uses both.

## Environment

`SF_DB_PATH`, `SF_MAX_MESSAGES` (100000), `SF_DRAIN_RATE` (2000), `SF_MAX_INFLIGHT` (500), `SF_INFLIGHT_TIMEOUT_S` (30), `SF_STATUS_INTERVAL_S` (5), `SF_SQLITE_SYNC` (`normal` survives a killed process, `full` also survives power loss).

## Status

`agri/status/<node>` is published every `SF_STATUS_INTERVAL_S` with `wan_state` and `queue_len`, while the link is up.

## Tests

Linux: `python3.12 tools/run_tests.py services/sfqueue`

Windows: `py -3.12 tools\run_tests.py services/sfqueue`
