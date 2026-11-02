# agri_common

Shared package for all services: message schemas, validation, the MQTT client wrapper, configuration helpers, time and `msg_id` helpers, the duplicate cache, and the in-memory fake broker used by every service test.

| Module | Content |
|---|---|
| `schemas/*.json` | One JSON Schema (draft-07) per message kind: `sensor`, `actuator`, `anomaly`, `power`, `status`, `results`, `cmd`. Unknown fields are rejected. This is the contract in `docs/message-contract.md`. |
| `schema` | `parse`, `validate`, `encode`, `decode`, `split_topic`, `topic_for`, and `InvalidMessage` with a bounded `reason`, safe as a metric label. Validators are compiled with fastjsonschema, because this runs per message on a 0.25 CPU container. |
| `mqtt` | `BrokerClient` interface and `MqttClient` on paho. Back-off from 1 s to 60 s, persistent session, resubscribe on connect, ack callbacks. `publish` returns `False` while disconnected and never hands the message to paho, so paho does not buffer an outage behind the service's back. |
| `config` | `Env` strict parsers, `load_mqtt`, placement, node, edge, device filter and profile helpers. Invalid values raise `ConfigError`; nothing falls back silently. |
| `timeutil` | `to_ts` floors to milliseconds. Flooring keeps `t_sensor <= t_decision <= t_actuator` on one clock; rounding did not. |
| `ids` | `new_msg_id`, `reading_msg_id`, `virtual_device_id`, `edge_of_virtual_device`, `DeviceFilter`. |
| `dedup` | `DedupCache`, a bounded least-recently-seen cache. |
| `metrics` | `new_registry`, `serve_metrics`. |
| `testing` | `FakeBroker`, `FakeClient`, `FakeClock`, `client_factory`. |
| `testdata/rule_vectors.json` | Threshold and hysteresis vectors shared by `services/decision` and the firmware. |

Sessions are persistent, so client ids must be stable. Each service builds its id from `NODE_ID` or `EDGE_ID`, never from the container hostname. The broker queues QoS 1 messages for a disconnected client up to its `max_queued_messages`; `broker/` has to set that high enough for the longest outage.

## Fake broker

`FakeBroker` is one Mosquitto in memory. It runs without threads: a publish is delivered before `publish` returns, breadth first, so tests are deterministic.

| Behaviour | How |
|---|---|
| Wildcards | `+` and `#`, matched by paho's own function |
| QoS 1 offline queue | Persistent session (`clean_session=False`) queues while disconnected and delivers in order on `reconnect()` |
| Clean session | Filters and queue are forgotten on `drop()` |
| Redelivery to subscribers | `broker.duplicate(filter, copies)` |
| Lost PUBACK | `client.lose_next_pubacks(n)`; the message reached the broker, the ack did not, and it is sent again with the dup flag on `reconnect()` |
| Link failure seen at once | `client.drop()`, then `client.reconnect()`; `publish` returns `False` in between |
| Link failure not seen yet | `client.set_blackhole(True)`; QoS 1 publishes are accepted and held until the next `reconnect()`, as paho holds them until keepalive notices |

`client_factory({"host": broker})` builds clients from `MqttSettings`, so a service test can use its real configuration.

## Rule vectors

Each case starts with a closed valve. Each step gives the reading time `t` in seconds, the soil moisture and the expected action (`open`, `close` or `null`). The time is the reading's own timestamp, never its arrival time.

## Use from another package

Add `-r ../common/requirements.txt` to the package requirements and `../common` to `pythonpath` in `pytest.ini`. Other tools can read the schema files from `services/common/agri_common/schemas/`.

## Tests

Linux: `python3.12 tools/run_tests.py services/common`

Windows: `py -3.12 tools\run_tests.py services/common`
