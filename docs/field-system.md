# Physical field system

Two ESP32 nodes (edge), one hub laptop near the field (fog) and the Cloud VM (cloud). It serves RQ2 (component failures) and RQ3 (node energy, security, TLS cost). Physical latencies are never merged with virtual results.

## Hub

Ubuntu 24.04 amd64 laptop running the same images as Fog (`infra/compose/hub`).

| Item | Value |
|---|---|
| Access point | `agri-field`, WPA2, 2.4 GHz, fixed channel, country TR |
| Field network | 192.168.50.0/24: hub .1, N1 .10, N2 .11 as fixed leases |
| Internet from field | None, no NAT |
| Uplink | Ethernet or USB tethering |
| Time | chrony server, `allow 192.168.50.0/24` |
| Broker | `192.168.50.1:1883` user and password, `192.168.50.1:8883` TLS |
| Firewall | 1883, 8883, 123 only from the field network; SSH only from the uplink |
| Power | Sleep and lid-close actions disabled |

Only the hub connects to the cloud (NSX DNAT 8883, TLS).

## Nodes

| Node | Role | Hardware |
|---|---|---|
| N1 | `field` | Soil moisture GPIO34 (10 cm), GPIO35 (30 cm), DS18B20 GPIO4, YF-S201 GPIO27, relay GPIO26 to 5 V pump, INA219 on I2C GPIO21/22 at 0x40 |
| N2 | `climate` | BME280 at 0x76 or 0x77, BH1750 at 0x23, rain AO GPIO34 and DO GPIO25 |

Build flags: `NODE_ROLE=field|climate`, `MODE=edge|fog|cloud`, `MQTT_TLS=off|on`. `t_actuator` is the moment the flow starts.

| MODE | Behaviour |
|---|---|
| `edge` | Rule on the node with the decision service thresholds; sends summaries and sparse values; irrigation continues without hub or WAN |
| `fog`, `cloud` | Raw data to the hub broker; acts on commands; the pump closes when the connection is lost |

Nodes connect only to the hub broker in every mode.

## Field experiments

| Matrix | Factors | Measures |
|---|---|---|
| `field-f1.yml` | architecture {edge, fog, cloud} × TLS {off, on}, 3 × 15 min | N1 energy, latency, Wi-Fi and WAN bytes, data leaving the field |
| `field-f2.yml` | fault {wan, hub, node N2} × architecture, fault 2 min (wan also 10 min), 3 repetitions | decisions during the fault, pump state, data loss, detection and recovery time |
