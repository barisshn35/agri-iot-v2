# broker

Mosquitto 2.0 configuration for the three brokers, ACL roles, certificate and user scripts. Edge VMs have no broker. No bridges anywhere: the gateway carries everything between tiers, with its own store-and-forward queue.

## Listeners

The brokers run on a defined Docker bridge network. A container does not hold the VM addresses, so `mosquitto.conf` declares container ports without a bind address and `infra/compose/<vm>/docker-compose.yml` publishes each one on exactly one VM address.

| Broker | Host address | Container port | Protocol | Clients |
|---|---|---|---|---|
| Fog | `10.10.1.1:1883` (field-net) | 1883 | MQTT, user and password | Edge VMs |
| Fog | `127.0.0.1:1883` | 1883 | same | Tools on the Fog VM |
| Fog | `10.20.0.12:1884` (mgmt-net) | 1884 | same | Only the Monitoring VM: panel and orchestrator |
| Fog | none | 1883 | same | Containers of the Fog stack, as `mosquitto:1883` |
| Cloud | `10.10.3.1:8883` (wan-b) | 8883 | TLS 1.2+, user and password | Fog gateway |
| Cloud | `10.20.0.11:8883` (mgmt-net) | 8883 | same | NSX DNAT from the hub, monitor, orchestrator, router |
| Cloud | none | 8883 | same | Containers of the Cloud stack, as `mosquitto:8883` |
| Hub | `192.168.50.1:1883` | 1883 | MQTT, user and password | ESP32 nodes |
| Hub | `192.168.50.1:8883` | 8883 | TLS 1.2+ | ESP32 nodes with `MQTT_TLS=on` |
| Hub | `127.0.0.1:1883` | 1883 | same as field | Tools on the hub, the field orchestrator |
| Hub | `10.30.0.2:1883` (VPN) | 1884 | MQTT, only user `monitor` | Only the Monitoring VM, through the tunnel: the panel while idle |
| Hub | none | 1883 | same | Containers of the hub stack, as `mosquitto:1883` |

The Fog monitor listener port is `1884`. Port 1883 is not published on mgmt-net. A published port bypasses ufw, so `infra/firewall-role.sh fog` adds a DOCKER-USER rule that drops 1884 from everything but the Monitoring VM.

The Cloud certificate must list `mosquitto`, because the Cloud decision service and the exporter connect by that name over TLS. `gen-server-cert.sh` adds it. Add the public NSX address with `--san`, otherwise the hub cannot verify the certificate.

`max_connections` is a per-listener directive, so it sits directly under its `listener` line.

| Listener | Limit | Why |
|---|---|---|
| Cloud 8883 | 32 | Open to the internet through DNAT without a source restriction. Expected clients: Fog gateway, hub, decision, panel, orchestrator, router, exporter |
| Fog 1883 | 1024 | Three clients per Edge VM, so this does not limit the number of Edge VMs in practice |
| Fog 1884 | 16 | Panel and orchestrator |
| Hub 1883, 8883 | 64 | Two nodes and the hub stack |
| Hub 1884 | 4 | The panel |

## Roles and users

`add-user.sh` generates a `user` block per user from `roles/<tier>/<role>.acl`, replacing `@USER@` with the user name. Everything not granted is denied, and no block applies to anonymous clients, which are refused anyway.

| Role | Tier | User name | Used by | Grant |
|---|---|---|---|---|
| `edge-vm` | fog | `<EDGE_ID>`, enforced as `edge<k>` | vsensors of one Edge VM | Write `raw/agri/<EDGE_ID>/{sensors,actuator,power,status}/+`, read `raw/agri/<EDGE_ID>/cmd/+` |
| `edge-vm` | cloud | same | Nobody, Edge VMs reach the cloud only through the Fog broker | Nothing |
| `device` | fog | device id | A real device on the Fog broker | Own topics under `raw/agri/+/...` |
| `device` | hub | `n1`, `n2` | ESP32 nodes | Own topics under `raw/agri/...`, read its own retained configuration `field/config/<user>` |
| `device` | cloud | device id | Nobody, nodes connect only to the hub | Nothing |
| `gateway` | fog | `gateway-<NODE_ID>` | Gateway on Fog and Edge VMs | Read raw uplink and `agri/cmd/+`, write `agri/{sensors,actuator,power,status}/+` and `raw/agri/+/cmd/+` |
| `gateway` | cloud | `gateway-fog` | Fog gateway upstream, `PLACEMENT=cloud` | Write `agri/{sensors,actuator,power,status}/+`, read `agri/cmd/+` |
| `gateway` | hub | `gateway-hub` | Hub gateway | As on Fog, with prefix `raw/agri` |
| `decision` | all | `decision-<NODE_ID>` | Decision service | Read `agri/{sensors,actuator}/+`, write `agri/{cmd,anomaly}/+`, its results topic and `agri/status/<user>` |
| `monitor` | all | `monitor`, `orchestrator` | Panel, orchestrator | Read `agri/{sensors,actuator,anomaly,power,status,results}/+`. No write, no `raw/`, no `agri/cmd/` |
| `router` | cloud | `router` | Router status messages | Write `agri/status/router` |
| `hub` | cloud | `hub` | Hub gateway upstream | `n1` and `n2` only: write readings, confirmations, power and hub status nodes, read their commands |
| `hub` | hub | `hub` | Operator tools on the hub, `field/fault.sh`, `field/node-config.sh` | Write `agri/status/hub`, `agri/status/fieldfog`, `field/config/n1`, `field/config/n2` |
| `nodewatch` | hub | `nodewatch` | Node heartbeat watcher | Read `raw/agri/status/+`, write `agri/status/nodewatch` |
| `exporter` | all | `exporter` | mosquitto-exporter | Read `$SYS/#` |

Upstream sync adds four grants (`docs/upstream-sync.md`): Fog `decision` writes `sync/event/+` and `sync/summary/+`, Fog `gateway` reads them, Cloud `gateway` writes them, Cloud `monitor` reads them. No other role gets a `sync/` topic, and the forwarder logs in to the Cloud broker as the existing user `gateway-fog`.

On the hub `per_listener_settings` is `true`, so each listener names its own `password_file` and `acl_file`. `add-user.sh hub monitor monitor` writes the user `monitor` only to `secrets/passwd-monitor` and `secrets/acl-monitor`, the files of listener 1884. No other user can log in there, and `monitor` cannot log in on the field listeners. The user `orchestrator`, also role `monitor`, stays in the normal files and connects locally. Add at least one hub user before starting the broker, because Mosquitto refuses to start when a named file is missing. A real Mosquitto has not checked this setup; the tests use a model.

`exporter` and `nodewatch` are additions to the role list of the specification: the exporter needs `$SYS`, and nodewatch must not hold gateway rights.

Mosquitto checks a subscription at delivery time, so `tests/test_acl.py` tests delivery and publication of every topic for every role, and also that the real subscription filters of the services are covered.

## Threat model

| Threat | Exposure | Control | Remaining risk |
|---|---|---|---|
| Eavesdropping on the WAN | Fog or hub to Cloud | TLS 1.2+ with server verification against the project CA | The CA key must stay off the VMs |
| Password guessing on Cloud | Port 8883 through NSX DNAT, no source restriction because the hub address can change | No anonymous access, PBKDF2 password file, passwords of at least 12 characters, `max_connections 32` | No rate limit on attempts; logs show failed connections |
| Connection flood on Cloud | Same | `max_connections 32`; the broker refuses further clients | Flood can occupy all slots and block the hub; store-and-forward holds data until it ends |
| Stolen device or Edge credential | Fog or hub broker | Own raw topics only; cannot publish `agri/...`, cannot read other devices | It can send false readings for its own devices; the gateway validates only the schema |
| Stolen gateway credential | Fog broker | Cannot issue commands on `agri/cmd/+` or results | It can rewrite readings and send raw commands to devices. The role is shared across Edge VMs by design because MQTT cannot match device id prefixes |
| Stolen hub credential | Cloud broker | Only `n1`, `n2` and hub status nodes | False field data in the cloud |
| Stolen monitor credential | Fog 1884, Cloud 8883 | Read only, no raw data, no commands | Telemetry disclosure |
| Unauthorised client on the Fog monitor listener | mgmt-net, VPN clients | DOCKER-USER rule admits only the Monitoring VM, and authentication still applies | A compromised Monitoring VM |
| Plain MQTT on field-net | Fog, hub | Isolated field-net or WPA2 network, user and password | Readable by anyone on that network; TLS cost is itself measured in RQ3 |
| Broker memory exhaustion by a stalled subscriber | All | `max_queued_messages`, `max_queued_bytes`, `max_packet_size` | Queue overflow drops messages; the bound is sized below |
| Data leaving the field | Hub to Cloud | ACL limits what the hub may publish, raw topics stay local | Cloud placement sends readings by design; measured in RQ3 |
| Attacks by compromised containers | All | Non-root, read-only root, no capabilities, defined bridge network | cAdvisor runs as root with read-only host mounts, see `infra/compose/README.md` |

Attack experiments are out of scope.

## Queue sizing

A subscriber with a persistent session keeps receiving into its broker queue while it is away. The queue must hold a 10 minute outage at the largest fleet.

```
max_queued_messages = D x R x T x S
                    = 1000 x 1 x 600 x 1.1 = 660000

max_queued_bytes    = max_queued_messages x B
                    = 660000 x 512 = 337920000
```

| Symbol | Value | Meaning |
|---|---|---|
| D | 1000 | Largest device count in the matrix |
| R | 1 Hz | Fastest reading rate per device |
| T | 600 s | Longest outage |
| S | 1.1 | Other messages on the same subscription. A device confirms at most one command per 60 s hold time, about 2 %, plus status messages |
| B | 512 bytes | Upper bound of a reading payload, about 200 bytes in practice |

Both limits count per client. `max_queued_bytes` matters as much as the message count: the 64 MB of the old configuration would have cut the queue at about a third. In a full worst case one client costs about 660000 x 900 bytes, or 600 MB with broker overhead. That fits Fog (4 GB) and Cloud (8 GB).

The same outage is the gateway's own queue when the WAN fails: `SF_MAX_MESSAGES` defaults to 660000 in the compose files, because the sfqueue default of 100000 lasts only 100 s at 1000 readings per second.

Other settings that the services depend on:

| Setting | Value | Why |
|---|---|---|
| `persistence`, `persistent_client_expiration 7d` | on | Commands issued during an outage wait on the broker. Client ids `decision-<NODE_ID>`, `gateway-<NODE_ID>`, `gateway-<NODE_ID>-up`, `gateway-<NODE_ID>-sync`, `vsensors-<EDGE_ID>` use `clean_session=false`. Sessions survive a broker restart in the `mosquitto-data` volume |
| `autosave_interval 300` | 5 min | Saving a large queue blocks the broker. A clean stop always saves. The compose stop grace is 60 s for this reason |
| `queue_qos0_messages false` | | All traffic is QoS 1 |
| `max_inflight_messages 100` | | Above rate x RTT on the local links |
| `set_tcp_nodelay true` | | Latency is measured |

The broker is infrastructure: `infra/compose/switch-placement.sh --reset-state` and the orchestrator's teardown never stop, remove or restart it, and `mosquitto-data` is kept. Persisted sessions would therefore carry over between runs. To prevent that, the orchestrator's `reset` phase connects once with `clean_session=true` (MQTT 3.1.1) for every client id the experiment uses, on Fog and Cloud, which makes Mosquitto discard each stored session and its queue. It then checks through `mosquitto-exporter` that no message is stored besides the retained ones. A message of another run that still arrives is `foreign_run` and makes the run `invalid`. Details in `experiments/README.md`, "Broker sessions". No manual `down` is needed before a campaign.

## Setup

On the admin machine, once:

```
broker/gen-ca.sh
broker/gen-server-cert.sh cloud --san <public NSX address>
broker/gen-server-cert.sh hub --san hub.agri-field --san 192.168.50.1
```

The hub certificate carries both names because the firmware connects to `192.168.50.1` and verifies `hub.agri-field`: IP SAN matching in mbedTLS is unverified, see `firmware/README.md`. Copy `<tier>/secrets/certs/` to the VM. The CA private key stays on the admin machine. Fog needs `ca.crt` only, at `broker/fog/secrets/certs/ca.crt`, for the gateway upstream link.

Users, on the VM of the broker. The password is asked twice, or read from stdin:

```
broker/add-user.sh --roles fog
broker/add-user.sh fog edge1 edge-vm
broker/add-user.sh fog gateway-edge1 gateway
broker/add-user.sh fog decision-edge1 decision
broker/add-user.sh fog gateway-fog gateway
broker/add-user.sh fog decision-fog decision
broker/add-user.sh fog monitor monitor
broker/add-user.sh fog orchestrator monitor
broker/add-user.sh fog exporter exporter
broker/add-user.sh cloud gateway-fog gateway
broker/add-user.sh cloud decision-cloud decision
broker/add-user.sh cloud hub hub
broker/add-user.sh cloud router router
broker/add-user.sh cloud monitor monitor
broker/add-user.sh cloud orchestrator monitor
broker/add-user.sh cloud exporter exporter
broker/add-user.sh hub n1 device
broker/add-user.sh hub n2 device
broker/add-user.sh hub gateway-hub gateway
broker/add-user.sh hub decision-hub decision
broker/add-user.sh hub nodewatch nodewatch
broker/add-user.sh hub hub hub
broker/add-user.sh hub monitor monitor
broker/add-user.sh hub orchestrator monitor
broker/add-user.sh hub exporter exporter
```

`infra/edge-new.sh <k>` prints the three lines for a new Edge VM. All three scripts take `--dry-run`.

The container runs as uid and gid 1883 and reads through the group:

```
sudo chgrp -R 1883 broker/<tier>/secrets
sudo find broker/<tier>/secrets -type d -exec chmod 2750 {} +
```

After a user change: `docker compose kill -s HUP mosquitto`, in the stack directory, or restart the broker.

## Tests

Linux: `python3.12 tools/run_tests.py broker`

Windows: `py -3.12 tools\run_tests.py broker`

The tests need no Docker and no Mosquitto. `tests/mqttmodel.py` is a small model of Mosquitto topic matching and ACL evaluation, so behaviour on a real broker is not proven by them. Shell tests run through bash and skip visibly when bash or openssl is missing.
