# Architecture

The thesis has one axis: edge, fog and cloud computing compared. The same application, a threshold irrigation rule plus Isolation Forest anomaly detection, runs from one code base at the three tiers. Only the decision location changes. A component belongs here only when its result changes with the architecture.

```mermaid
flowchart LR
    S["Virtual sensors"] --> F["Fog VM: Mosquitto, gateway, decision"]
    E["Edge VMs: gateway, decision"] --- F
    F -- "wan-a, netem" --> R["Router VM"]
    R -- "wan-b, netem, TLS 8883" --> C["Cloud VM: Mosquitto, decision"]
    M["Monitoring VM: panel, Prometheus, orchestrator"] -. mgmt-net .- E
    M -. mgmt-net .- F
    M -. mgmt-net .- C
    M -. mgmt-net .- R
    N["ESP32 N1 and N2"] --> H["Hub desktop: Fog stack"]
    H -- "NSX DNAT 8883, TLS" --> C
```

## Research questions and output groups

| Group | Question |
|---|---|
| `rq1_performance` | Decision latency (p50, p95, p99) and scalability under rural network conditions and growing device counts |
| `rq2_resilience` | Decision continuity and data loss when cloud, fog or a sensor node fails; effect of store-and-forward |
| `rq3_cost_security` | Traffic, resource and energy use; RQ3b, the trade-off between computation and traffic in anomaly detection; data leaving the field, attack surface, TLS cost |

Anomaly F1 is a validity check of the setup and not a measure of the architectures. See [anomaly-detection.md](anomaly-detection.md).

## Names

This table is the single definition of names not fixed elsewhere. Use them unchanged.

| Kind | Names |
|---|---|
| Python packages | `agri_common` (`services/common`), `sfqueue`, `decision`, `gateway`, `vsensors`, `nodewatch`, `agri_infra` (`infra`), `app` (`monitor`), `agri_exp` (`experiments`), `analysis` |
| Extra test package | `services/integration`: end-to-end tests across the services with the fake broker from `agri_common.testing` |
| Compose services | `vsensors`, `gateway`, `decision`, `nodewatch`, `mosquitto`, `cadvisor`, `mosquitto-exporter` |
| Images | `agri-iot/<service>:<version>` |
| Shared variables | `PLACEMENT`, `EDGE_ID`, `NODE_ID`, `NET_PROFILE`, `MQTT_HOST`, `MQTT_PORT`, `MQTT_USER`, `MQTT_PASSWORD`, `MQTT_TLS`, `MQTT_CA_FILE`, `UPSTREAM_MQTT_HOST`, `UPSTREAM_MQTT_PORT`, `UPSTREAM_MQTT_USER`, `UPSTREAM_MQTT_PASSWORD`, `DEVICE_FILTER`, `MGMT_IP`, `METRICS_PORT`, `DECISION_STORE_AND_FORWARD`, `GATEWAY_PUBLISHER`, `ANOMALY_RATE`, `ACK_TIMEOUT_S`, `UPSTREAM_MQTT_TLS`, `UPSTREAM_MQTT_CA_FILE`, `MQTT_KEEPALIVE_S`, `DEDUP_SIZE`, `LOG_LEVEL` |
| Queue variables | `SF_DB_PATH`, `SF_MAX_MESSAGES`, `SF_DRAIN_RATE`, `SF_MAX_INFLIGHT`, `SF_INFLIGHT_TIMEOUT_S`, `SF_STATUS_INTERVAL_S`, `SF_SQLITE_SYNC` |
| Decision variables | `EXPERIMENT_DEVICES`, `ANOMALY_QUEUE_SIZE`, `ANOMALY_MODE` (`thread` default, `process` scores in a child process, see `services/decision/README.md`) |
| Gateway variables | `RAW_PREFIX`, `MAX_PAYLOAD_BYTES`, `FUTURE_TOLERANCE_S` |
| Upstream sync variables | `UPSTREAM_SYNC`, `SYNC_SUMMARY_S`, `SYNC_FORWARD`, `SYNC_SF_DB_PATH`, see `docs/upstream-sync.md` |
| Upstream sync topics | `sync/event/<device_id>`, `sync/summary/<device_id>` |
| Upstream sync metrics | `sync_info{role,upstream_sync,summary_s}`, `sync_produced_messages_total{kind}`, `sync_forwarded_messages_total{kind,outcome}`, `sync_queue_length`, `sync_lost_messages_total`, `sync_drain_seconds`; full list in `docs/upstream-sync.md` |
| Placement extras with sync | `infra/compose/placement-sync.tsv` |
| Sensor fleet variables | `DEVICES`, `SENSOR_INTERVAL_S`, `VSENSORS_MODE`, `SEED`, `DURATION_S`, `RUN_ID`, `TIME_SCALE`, `SIM_START_HOUR`, `JITTER`, `RATE_SKEW`, `DATASET_PATH`, `SCAN_STATION`, `SCAN_START`, `SCAN_END`, `REPLAY_PATH`, `REPLAY_DEVICE`, `LABELS_PATH`, `ACK_DELAY_MS` |
| Infrastructure variables | `AGRI_VERSION`, `FIELD_IP`, `WAN_B_IP`, `VSENSORS_DATA_DIR`, `LOG_MAX_SIZE`, `LOG_MAX_FILE`, `<SERVICE>_MQTT_USER`, `<SERVICE>_MQTT_PASSWORD`, `<SERVICE>_MEM_LIMIT` |
| Nodewatch variables | `NODEWATCH_TARGETS`, `NODEWATCH_INTERVAL_S`, `NODEWATCH_MISSED` |
| Field variables | `FIELD_STATUS_MQTT_PASSWORD`, `HUB_ENV_FILE`, `COMPOSE_DIR`, `FIELD_DATA_DIR`, `FAULT_LOG`, `FAULT_STATE_DIR`, `FIELD_ROOT`, `WG_PORT` |
| Field environment file | `experiments/env-field.yml`: `wifi_if`, `paths.monitoring_state_dir` |
| Nodewatch metrics | `nodewatch_node_up{target}`, `nodewatch_last_seen_timestamp_seconds{target}`, `nodewatch_heartbeats_total{target}`, `nodewatch_events_total{event,target}`, `nodewatch_ignored_messages_total{reason}`, `nodewatch_link_up` |
| Panel variables | `FOG_MQTT_*`, `CLOUD_MQTT_*`, `SESSION_SECRET`, `PROMETHEUS_TARGETS_DIR`, `SCRAPE_INTERVAL`, `RETENTION_DAYS`, `STALE_AFTER`, `FUTURE_TS_TOLERANCE`, `SESSION_HOURS`, `LOCKOUT_ATTEMPTS`, `LOCKOUT_SECONDS`, `ENERGY_MAX_GAP`, `COOKIE_SECURE`, `DB_PATH` |
| Panel state variables | `HUB_MQTT_*`, `EXPERIMENT_STATE_DIR`, `RUN_DATA_DIR`, `ANALYSIS_OUTPUT_DIR`, `*_HOST_DIR`, `STATE_POLL_S`, `STATE_STALE_S`, `INTERNAL_BIND`, `INTERNAL_PORT` |
| Broker roles | `device`, `edge-vm`, `gateway`, `decision`, `monitor`, `router`, `hub`, `exporter`, `nodewatch` |
| MQTT client ids | `monitor-fog`, `monitor-cloud`, `monitor-hub`, `orchestrator-fog`, `orchestrator-cloud`, `decision-<NODE_ID>`, `gateway-<NODE_ID>`, `gateway-<NODE_ID>-up`, `gateway-<NODE_ID>-sync`, `vsensors-<EDGE_ID>`, `orchestrator-hub`, `nodewatch-<NODE_ID>`, `fieldfog-fault-<pid>-<state>` |
| Device ids | Virtual: `vs-<EDGE_ID>-<nnnn>`; field: `n1`, `n2` |
| Reading `msg_id` | Virtual: `<RUN_ID>.<device_id>.<seq>` |
| Reading status field | `sensor_faults`: optional array in `sensor.json`, see `docs/message-contract.md` |
| `load_generator` | Role value of `vsensors` in `resources_roles`, `rq3_cpu`, `rq3_memory`, outside every architecture total |
| Metrics ports | decision 9108, vsensors 9109, gateway 9110, cAdvisor 9111, node_exporter 9100, mosquitto-exporter 9234, nodewatch 9112 |
| Queue metrics | `sf_queue_length`, `sf_dropped_messages_total`, `sf_drain_seconds` (gauge, last completed drain), `sf_store_enabled`, `sf_lost_messages_total`, `sf_drains_total` |
| Gateway metric | `gw_info{placement,publisher}` |
| Decision metrics | `decision_ack_timeouts_total`, `decision_info{placement,store_and_forward}` |
| Router metrics | `agri_wan_tx_bytes_total{iface}`, `agri_wan_rx_bytes_total{iface}`; `iface` is `wan-a` or `wan-b`; `agri_router_profile_info{profile}` 1 for the saved netem profile; textfile `agri_router.prom` |
| Router variables | `MQTT_PUBLISH_TIMEOUT_S` |
| Orchestrator metrics | `agri_run_phase{phase}`, `agri_run_results_total`; textfile `agri_orchestrator.prom` |
| Orchestrator settings | `state_dir`, `textfile_dir`, `panel_internal_url` |
| RQ3b and validity chart ids | `rq3b_compute_traffic_table`, `rq3b_compute_traffic_chart`, `rq3_anomaly_validity_table` |
| Scalability configuration | `analysis/scalability_limits.json`, limits `primary` and `sensitivity`, chart id `rq1_scaling_limits_table` |
| Run status | `ok`, `invalid`, `incomplete`, `failed`, `interrupted` |
| Status node names | `router`, `fieldfog`, `hub`, `n1`, `n2`, `nodewatch`, `gateway-<NODE_ID>`, `decision-<NODE_ID>` |

## Source layout

| Folder | Content |
|---|---|
| `services/` | Application services and the shared package |
| `broker/` | Mosquitto configurations, ACL, certificate and user scripts |
| `infra/` | VM template, netplan, inventory, firewall, chrony, compose, WireGuard |
| `router/` | netem profiles, outages, counters |
| `monitor/` | Panel and Prometheus configuration |
| `field/` | Hub preparation and fault injection |
| `firmware/` | ESP32 firmware |
| `experiments/` | Orchestrator and matrices |
| `analysis/` | Statistics, tables, figures |
| `tools/` | Test runner and comment check |
