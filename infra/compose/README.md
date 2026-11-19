# infra/compose

One Docker Compose stack per VM: `edge`, `fog`, `cloud`, `hub`. `placement.tsv` decides which services run. No file assumes a number of Edge VMs: each Edge VM takes its identity from `/etc/agri-iot/edge.env`, written by `infra/edge-new.sh <k> --apply`.

## Files

| File | Purpose |
|---|---|
| `<vm>/docker-compose.yml` | The stack, project name `agri-<vm>` |
| `<vm>/.env.example` | Copy to `<vm>/.env` on the VM and fill in the passwords. The Edge example holds no identity lines |
| `<vm>/placement.env` | Written by `switch-placement.sh`, ignored by git |
| `placement.tsv` | `placement`, `vm`, space separated services. No comments, no header. Rows for `edge`, `fog`, `cloud` follow `docs/placement.md`; `hub` rows are the Fog stack plus `nodewatch`. Metrics services are not listed |
| `compose.sh` | `docker compose` with the right files, env files and profiles |
| `switch-placement.sh` | Applies a placement on one VM |
| `Makefile` | `make up|down|logs|ps|metrics-up VM=edge|fog|cloud|hub`, also `config`, `build`. `S=<service>` limits `logs` |

Env files, later wins: `/etc/agri-iot/edge.env` (Edge only), `<vm>/.env`, `<vm>/placement.env`. Shell variables win over all of them.

On an Edge VM the identity (`EDGE_ID`, `NODE_ID`, `MQTT_HOST`, `MQTT_PORT`, `FIELD_IP`, `MGMT_IP`) comes only from `/etc/agri-iot/edge.env`. `edge/.env` is read after it, so an identity line there would override it: an `.env` copied from another Edge VM, or from an old example that still had `EDGE_ID=edge1`, would run Edge2 as edge1. `edge/.env.example` therefore has no identity lines, and `compose.sh` prints a warning naming any identity key it finds in `edge/.env`. Remove those lines.

## Network

Every service is on the defined bridge network `agri` of its stack. There is no host networking, so the old assumptions change:

| What | How |
|---|---|
| Fog broker addresses | Published: `10.10.1.1:1883`, `127.0.0.1:1883`, `10.20.0.12:1884`. Inside the container Mosquitto listens on all addresses of the container |
| Fog gateway and decision | `MQTT_HOST=mosquitto`, port 1883. `127.0.0.1` inside a container is the container itself |
| Fog gateway upstream | `10.10.3.1:8883`, leaves through Docker NAT, then wan-a and the static route via the router |
| Cloud decision and exporter | `mosquitto:8883` with TLS. The certificate lists the name `mosquitto` |
| Edge services | `10.10.1.1:1883`, leave through Docker NAT over field-net. There is no broker on the VM |
| Metrics | Published on `MGMT_IP` only, for Prometheus on the Monitoring VM |
| Published ports and ufw | A published port bypasses ufw. `infra/firewall-role.sh` writes the DOCKER-USER block |

Consequences to keep in mind:

- The addresses must exist when Docker starts a container, so apply netplan before the first `up`.
- Docker sets `net.ipv4.ip_forward=1` on every VM with Docker, including Fog. Fog still does not route between its networks, because Docker sets the FORWARD policy to DROP and ufw has `deny routed`. `verify.sh` checks `isolation:edge-/->cloud` and `isolation:cloud-/->field`.
- Bridge networking adds Docker NAT to the measured path, the same in all three placements. The thesis should state this as a threat to validity.

## Metrics profile

`metrics` holds `cadvisor` on every stack and `mosquitto-exporter` on `fog`, `cloud`, `hub`. Edge has no broker, so no exporter.

| Service | Host port | Limits |
|---|---|---|
| `cadvisor` | `${MGMT_IP:-127.0.0.1}:9111`, container 8080 | Edge 0.1 CPU, 96 MB. Fog, Cloud, Hub 0.2 CPU, 128 MB. Housekeeping 10 s, `--enable_metrics=cpu,memory` |
| `mosquitto-exporter` | `${MGMT_IP:-127.0.0.1}:9234` | 0.1 CPU, 64 MB. User `exporter`. Cloud uses `ssl://mosquitto:8883` with `SSL_CERT_FILE` |

Exceptions to the common rules, both unavoidable:

- `cadvisor` runs as root, because it reads `/var/lib/docker` and cgroups. Its mounts are read-only and its port reaches only the Monitoring VM.
- `mosquitto-exporter` has `healthcheck: disable`, because the image has no shell. Prometheus `up{job="mosquitto-exporter"}` is its check.

The Cloud broker healthcheck opens no connection. A TCP connect to the TLS listener without a handshake made Mosquitto log `Client connection from 127.0.0.1 failed: error:0A000126:SSL routines::unexpected eof while reading` every 15 s, which hid real TLS errors. It reads `/proc/net/tcp` and `/proc/net/tcp6` of the container instead and passes when a socket listens on 8883 (`22B3`, state `0A`). It needs no password, no extra listener and no new port. The Fog and hub brokers are probed on their plain 1883 listener with `nc -z`, which causes no TLS error; the hub 8883 listener is not probed.

## Limits and restart

| Service | Limit | Restart |
|---|---|---|
| `decision` on Edge | 0.25 CPU, 256 MB, fixed | `unless-stopped` |
| `decision` on Fog, Hub, Cloud | 1 GB, 1 GB, 2 GB memory, no CPU limit | `unless-stopped` |
| `gateway` | Edge 256 MB, Fog and Hub 512 MB | `unless-stopped` |
| `vsensors` | 256 MB | `on-failure:3`: a clean end with `DURATION_S` must not start the fleet again, because a start truncates `labels.csv` |
| `mosquitto` | none | `unless-stopped`, 60 s stop grace so a large queue can be saved |

`vsensors` has a 30 s stop grace so SIGTERM can flush `labels.csv`.

Container names are `agri-<vm>-<service>-1`, the `name` label in cAdvisor metrics.

## switch-placement.sh

```
bash switch-placement.sh <edge|fog|cloud> [--vm edge|fog|cloud|hub] [--net-profile good|rural|poor|bad|clear]
     [--gateway-publisher auto|sf_queue|direct] [--store-and-forward on|off] [--set KEY=VALUE]...
     [--metrics] [--no-fleet] [--reset-state] [--no-up] [--no-infra] [--wait] [--dry-run]
bash stop-services.sh [--vm edge|fog|cloud|hub] [--dry-run]
```

Infrastructure and placement services are handled apart. Infrastructure is `mosquitto`, `mosquitto-exporter` and `cadvisor` (Edge has only `cadvisor`). Placement services, also called architecture services, are the services of this VM's rows in `placement.tsv` other than `mosquitto`: `vsensors`, `gateway`, `decision`, and `nodewatch` on the hub. `switch-placement.sh` and `stop-services.sh` stop, remove and start placement services by name only, with each profile named. They never stop, remove or take down an infrastructure container, and neither runs `docker compose down`.

| Option | Effect |
|---|---|
| `--vm` | VM role. Default: `AGRI_VM`, else the host name (`edge<k>`, `fog`, `cloud`, `hub`) |
| `--net-profile` | `NET_PROFILE`, the `profile` label in results |
| `--gateway-publisher`, `--store-and-forward` | `GATEWAY_PUBLISHER`, `DECISION_STORE_AND_FORWARD`. "Without store-and-forward" means `direct` and `off` together |
| `--set KEY=VALUE` | Run parameters kept in `placement.env`. Allowed: `NET_PROFILE EXPERIMENT_DEVICES DEVICES SENSOR_INTERVAL_S VSENSORS_MODE SEED DURATION_S RUN_ID TIME_SCALE SIM_START_HOUR JITTER RATE_SKEW ANOMALY_RATE ACK_DELAY_MS ACK_TIMEOUT_S GATEWAY_PUBLISHER DECISION_STORE_AND_FORWARD SF_MAX_MESSAGES SCAN_STATION SCAN_START SCAN_END REPLAY_DEVICE LOG_LEVEL DEVICE_FILTER UPSTREAM_SYNC SYNC_SUMMARY_S ANOMALY_MODE DECISION_MEM_LIMIT`. `ANOMALY_MODE` must be `thread` or `process` (`services/decision/README.md`). `DECISION_MEM_LIMIT` is a size such as `320m`; on Edge it replaces the decision limit of 256m, on Fog and Cloud the defaults 1g and 2g. `UPSTREAM_SYNC` must be `on` or `off`; with `on` the services of this VM's row in `placement-sync.tsv` are started as well, today `gateway` on the Fog VM in the `edge` placement (`docs/upstream-sync.md`) |
| `--metrics` | Adds the `metrics` profile to `placement.env` |
| `--no-fleet` | Does not start `vsensors`, and stops it if it runs |
| `--reset-state` | Removes every placement service of this VM by name (`rm --stop --force`), then their volumes `gateway-data` and `decision-data` (`docker volume rm -f agri-<vm>_<volume>`, the `/data` queues). On Edge it also deletes `labels.csv`. Datasets next to it stay. `mosquitto-data` is not removed, so broker sessions and queued messages stay here; the orchestrator empties them with clean MQTT connections afterwards (`experiments/README.md`, "Broker sessions") |
| `--no-up` | Stops after the writes and removals, starts nothing |
| `--no-infra` | Does not start missing infrastructure. The orchestrator uses it and checks the infrastructure itself |
| `--wait` | `--wait --wait-timeout 120` on the start commands |
| `--dry-run` | Prints the plan, writes nothing |

Without `--reset-state`, the placement services that the placement does not start are removed by name: `docker compose --profile <s>... rm --stop --force <s>...`.

Start, unless `--no-up`: first `docker compose --profile metrics up -d --no-recreate <infrastructure>`, which starts a missing infrastructure container and never recreates a running one (skipped with `--no-infra`); then `docker compose --profile <s>... up -d --no-deps <s>...` for the placement services of `P`, so `depends_on` cannot touch `mosquitto`.

Exit code 2 means bad arguments or no table row. Docker errors pass through. `placement.env` is replaced on every call, so pass all parameters each time.

`stop-services.sh` stops every placement service of the VM by name (`docker compose --profile <s>... stop <s>...`) and nothing else. Teardown and the end of a campaign use it.

`AGRI_ALL_PROFILES=1 compose.sh <command>` passes every profile of the stack file by name (`--profile decision --profile gateway --profile metrics ...`), never the `*` wildcard. It reaches every service, the infrastructure included: `mosquitto` has no profile and is always in the project, and `mosquitto-exporter` and `cadvisor` are in `metrics`. So `AGRI_ALL_PROFILES=1 compose.sh stop` or `down` also stops the brokers and the metrics. Use it only to take a whole stack down by hand. The orchestrator no longer uses it; the field orchestrator still uses it for the hub.

### How the orchestrator calls it

Call with `bash`, in `infra/compose` on each VM, over SSH:

```
for vm in <edge VMs> fog cloud:   bash switch-placement.sh <P> --vm <role> --reset-state --no-up
for vm in cloud fog <edge VMs>:   docker ps -a --filter label=com.docker.compose.project=agri-<role>   (infra_check)
for vm in cloud fog <edge VMs>:   bash switch-placement.sh <P> --vm <role> --metrics --no-fleet --no-infra --net-profile <profile> \
                                       --gateway-publisher <pub> --store-and-forward <on|off> \
                                       --set EXPERIMENT_DEVICES=<n> --set DEVICES=<per edge> --set RUN_ID=<id> --set SEED=<seed> \
                                       --set ANOMALY_RATE=<rate> --set SENSOR_INTERVAL_S=<s> --wait
on each Edge VM, start fleet:     bash compose.sh --vm edge up -d vsensors
on each Edge VM, stop fleet:      bash compose.sh --vm edge stop vsensors
after the stop, read:             /var/lib/agri-iot/vsensors/labels.csv
teardown and at the end:          bash stop-services.sh --vm <role>
```

The reset needs two passes. A single pass would let clients still running on another VM reconnect and create a session right after the cleanup. Stop clients first (Edge), brokers' VMs last, then start in the reverse order.

`--wait` covers the services named in each start command, with their healthchecks. `mosquitto-exporter` has its healthcheck disabled, so it counts as started.

### Starting and checking the infrastructure by hand

```
cd infra/compose
AGRI_PROFILES=metrics bash compose.sh --vm fog up -d --no-recreate --wait --wait-timeout 120 mosquitto mosquitto-exporter cadvisor
AGRI_PROFILES=metrics bash compose.sh --vm cloud up -d --no-recreate --wait --wait-timeout 120 mosquitto mosquitto-exporter cadvisor
AGRI_PROFILES=metrics bash compose.sh --vm edge up -d --no-recreate --wait --wait-timeout 120 cadvisor
docker ps -a --filter label=com.docker.compose.project=agri-<role> --format '{{.Names}}\t{{.State}}\t{{.Status}}'
```

`mosquitto` and `cadvisor` must show `running` and `(healthy)`, `mosquitto-exporter` `running`.

## Paths on the VMs

| What | Path |
|---|---|
| `labels.csv` | Each Edge VM: `/var/lib/agri-iot/vsensors/labels.csv`, `/data/labels.csv` in the container. Readable by the SSH user, mode 0644. Deleting needs `--reset-state`, because uid 10001 owns it |
| Datasets | `/var/lib/agri-iot/vsensors/scan.csv`, `esp32.csv` |
| Edge identity | `/etc/agri-iot/edge.env` |
| Broker config and secrets | `broker/<tier>/`, `broker/<tier>/secrets/` in the checkout |

Fog and Cloud do not write `labels.csv`. `prepare.sh` creates the directory on all VMs, owned by uid 10001.

## Validation without Docker

`tests/test_compose_files.py` interpolates each file with its `.env.example` and checks the rules above. For `edge` it first reads `infra/tests/fixtures/edge1.env`, the `edge.env` that `edge-new.sh 1` writes; a test keeps the two equal. CI runs:

```
docker compose --env-file infra/compose/<vm>/.env.example -f infra/compose/<vm>/docker-compose.yml --profile metrics config --quiet
```

with `--env-file infra/tests/fixtures/edge1.env` in front for `edge`.

## Hub stack

`field/switch-mode.sh` wraps `switch-placement.sh --vm hub` and adds `DEVICE_FILTER=n1`. See `field/README.md`.

| Published | Container | Reached by |
|---|---|---|
| `192.168.50.1:1883`, `192.168.50.1:8883` | 1883, 8883 | Nodes |
| `127.0.0.1:1883` | 1883 | Tools on the hub: fault.sh, the orchestrator |
| `${MGMT_IP}:1883` | 1884, monitor listener, only user `monitor` | Monitoring VM through the tunnel |
| `${MGMT_IP}:9108`, `9110`, `9111`, `9112`, `9234` | Metrics | Monitoring VM through the tunnel |

On the hub `MGMT_IP` is the VPN address, 10.30.0.2 in `.env.example`. Without it the monitor listener falls back to `127.0.0.2`, because `127.0.0.1:1883` is already taken, and the metrics to `127.0.0.1`. Docker needs the address when it starts a container, so `field/prepare-hub.sh` orders Docker after `wg-quick@wg0` and the Wi-Fi address.

`nodewatch` reads `NODEWATCH_TARGETS`, `NODEWATCH_INTERVAL_S`, `NODEWATCH_MISSED`; it has no `PLACEMENT` and no volume. `decision` takes `DEVICE_FILTER`, `n1` by default on the hub and `*` on Cloud. The orchestrator sets `n1` on Cloud for a field run. The gateway does not take it, so N2 data still flows.
