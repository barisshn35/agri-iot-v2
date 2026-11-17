# gateway

Device gateway. Devices publish under a raw prefix. The gateway validates each message against `agri_common` schemas, removes repeated deliveries by `msg_id`, and forwards the unchanged bytes to `agri/...` on the broker chosen by `PLACEMENT`. Commands travel the other way. `docs/placement.md` is the routing table.

| PLACEMENT | Runs on | Subscribes | Publishes readings to | Takes commands from |
|---|---|---|---|---|
| `edge` | Each Edge VM | `raw/agri/<EDGE_ID>/...` on the Fog broker | Fog broker | Fog broker, own devices only |
| `fog` | Fog VM | `raw/agri/+/...` on the Fog broker | Fog broker | Fog broker |
| `cloud` | Fog VM | `raw/agri/+/...` on the Fog broker | Cloud broker over TLS | Cloud broker |

`UPSTREAM_MQTT_*` is read only with `PLACEMENT=cloud`. In `edge` and `fog` one MQTT connection does both directions.

With `raw/agri/+` a command returns on the prefix the device last used. A virtual device that has not been seen since a gateway restart gets the prefix from its id, `vs-<EDGE_ID>-<n>`. Any other unseen device is dropped and counted. The field hub sets `RAW_PREFIX=raw/agri`.

Uplink kinds are `sensors`, `actuator`, `power` and `status`. `status` follows the reading path, so in `cloud` it reaches the Cloud broker. A local consumer on the hub, such as nodewatch, should subscribe to the raw topic `raw/agri/status/+`, which stays local in every placement.

## Publisher

| `GATEWAY_PUBLISHER` | Effect | `gw_info{publisher}` | `sf_store_enabled` |
|---|---|---|---|
| `auto` (default) | Store-and-forward | `sf_queue` | 1 |
| `sf_queue` | Store-and-forward | `sf_queue` | 1 |
| `direct` | No queue, no database file; messages during an outage are lost and counted | `direct` | 0 |

`gw_info` always shows the effective publisher, never `auto`. `sfqueue` is a hard dependency of the image, so a broken image fails at start and cannot fall back to `direct` unnoticed.

The upstream session is persistent. Commands published while the WAN is down wait on the Cloud broker and arrive after reconnecting, in both publisher modes.

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PLACEMENT` | required | `edge`, `fog` or `cloud` |
| `MQTT_HOST` | required | Broker the devices use |
| `MQTT_PORT` | 1883, 8883 with TLS | |
| `MQTT_USER`, `MQTT_PASSWORD` | none | Set together |
| `MQTT_TLS` | `off` | |
| `MQTT_CA_FILE` | system store | |
| `MQTT_KEEPALIVE_S` | 15 | Also for the upstream link |
| `UPSTREAM_MQTT_HOST` | required in `cloud` | Cloud broker |
| `UPSTREAM_MQTT_PORT` | 8883, 1883 without TLS | |
| `UPSTREAM_MQTT_USER`, `UPSTREAM_MQTT_PASSWORD` | none | Set together |
| `UPSTREAM_MQTT_TLS` | `on` | |
| `UPSTREAM_MQTT_CA_FILE` | system store | The server certificate must list the address used in `UPSTREAM_MQTT_HOST` |
| `EDGE_ID` | none | Default for `NODE_ID`, `RAW_PREFIX`, `DEVICE_FILTER`. Required in `edge` unless `RAW_PREFIX` is fixed |
| `NODE_ID` | `EDGE_ID`, else `PLACEMENT` | MQTT client ids `gateway-<NODE_ID>` and `gateway-<NODE_ID>-up`, status node `gateway-<NODE_ID>`. Must be stable and unique |
| `RAW_PREFIX` | `raw/agri/<EDGE_ID>`, else `raw/agri/+` | `raw/agri`, `raw/agri/<name>` or `raw/agri/+` |
| `DEVICE_FILTER` | `vs-<EDGE_ID>-*`, else `*` | Comma separated patterns |
| `GATEWAY_PUBLISHER` | `auto` | |
| `MAX_PAYLOAD_BYTES` | 4096 | |
| `FUTURE_TOLERANCE_S` | 300 | Newer timestamps are rejected. Old ones are kept |
| `DEDUP_SIZE` | 100000 | Remembered message keys |
| `METRICS_PORT` | 9110 | 0 disables |
| `LOG_LEVEL` | `info` | |
| `SF_*` | | See `services/sfqueue/README.md`. The image sets `SF_DB_PATH=/data/sf-gateway.db` |
| `UPSTREAM_SYNC` | `off` | `on` with `SYNC_FORWARD=on` in `edge` or `fog`: forward `sync/event/+` and `sync/summary/+` to the Cloud broker. See `docs/upstream-sync.md` |
| `SYNC_FORWARD` | `off` | This gateway is the sync forwarder; the Fog compose file sets `on`. With `PLACEMENT=edge` the gateway then only forwards sync and routes nothing |
| `SYNC_SF_DB_PATH` | `sync-gateway.db` next to `SF_DB_PATH` | Queue file of the sync forwarder, MQTT client id `gateway-<NODE_ID>-sync` |

Invalid values stop the service with exit code 2.

## Metrics

`gw_info{placement,publisher}`, `gw_received_messages_total{kind}`, `gw_invalid_messages_total{kind,reason}`, `gw_filtered_messages_total{kind}`, `gw_deduplicated_messages_total{kind}`, `gw_routed_messages_total{kind,outcome}`, `gw_route_latency_seconds`, `gw_commands_received_total`, `gw_commands_forwarded_total`, `gw_commands_dropped_total{reason}`, `gw_link_up{link}`, and the `sf_*` set. `outcome` is `sent`, `queued` or `lost`. A sync forwarder also exports `sync_info{role="forwarder"}`, `sync_received_messages_total{kind}`, `sync_invalid_messages_total{reason}`, `sync_deduplicated_messages_total{kind}`, `sync_forwarded_messages_total{kind,outcome}` and the `sf_*` set of its own queue under the prefix `sync_`.

## Image

```
docker build -f services/gateway/Dockerfile -t agri-iot/gateway:0.1.0 services
```

## Tests

Linux: `python3.12 tools/run_tests.py services/gateway`

Windows: `py -3.12 tools\run_tests.py services/gateway`
