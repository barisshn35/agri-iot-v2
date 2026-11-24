# infra

VM template, network configuration, inventory, firewall, time synchronisation, Prometheus targets, WireGuard access and the compose stacks. `inventory.yml` is the single source: netplan, Edge files, targets, quota, firewall and `verify.sh` all read it. The stacks are described in `compose/README.md`, the brokers in `broker/README.md`.

All scripts run with `bash <script>`, take `--dry-run` and return 2 on bad arguments.

| Path | Purpose |
|---|---|
| `inventory.yml` | VMs, networks, interface names, Edge count, `access_host`, ports, sizing |
| `template/prepare.sh` | Template VM: Docker, chrony client, node_exporter with textfile collector, ufw, key-only SSH. Idempotent. `--seal` for the last run |
| `textfile-writer.sh` | Monitoring: lets the orchestrator user write the node_exporter textfile folder |
| `netplan/render.sh`, `netplan/install.sh`, `netplan/templates/` | Persistent netplan files per role |
| `firewall-role.sh <role>` | Role rules after cloning |
| `chrony/setup.sh`, `chrony/skew.sh` | chrony server or client, offset check, target below 1 ms |
| `verify.sh` | PASS or FAIL table of one VM against the inventory, CSV in `~/verify/` |
| `edge-new.sh <k>` | Files of Edge VM `edge<k>` |
| `quota.sh` | Org VDC quota for N Edge VMs |
| `prometheus/gen-targets.sh` | Writes `prometheus/targets/<job>.json` and `monitor/app/topology.json` |
| `access/` | WireGuard. `hub.conf.example` is the field hub client, `forward-hub.sh` the forwarding from Monitoring to the hub, see `docs/field-system.md` |

## Order of work

1. Template VM: `sudo bash infra/template/prepare.sh --ntp-server 10.20.0.10 --mgmt-cidr 10.20.0.0/24 --ssh-pubkey-file <key>`, then again with `--seal`, then add it to the catalog.
2. Clone the VMs. Check `ip -br a`: interface names are not fixed, adjust `interfaces` in `inventory.yml`, per role or per VM. In the vCD environment NIC0 is `ens160` (mgmt), NIC1 `ens192`, NIC2 `ens224`; the table per role is in `docs/testbed.md`.
3. On each VM, from the console: `bash infra/netplan/render.sh <vm>`, `sudo bash infra/netplan/install.sh infra/out/netplan/<vm>.yaml`. Set the host name. Edge VMs use `sudo bash infra/edge-new.sh <k> --apply` instead.
4. Monitoring: `sudo bash infra/chrony/setup.sh server --allow 10.20.0.0/24 --upstream none` and `sudo bash infra/textfile-writer.sh --user <ssh.user>`. Check on Monitoring and on each cloned VM, also after a reboot: `systemctl is-enabled chrony` prints `enabled`, `systemctl is-active chrony` prints `active`, on Monitoring `chronyc tracking` shows `Reference ID : 7F7F0101 ()` and `Stratum : 8`, and on the clients `chronyc sources` lists Monitoring (10.20.0.10) with `^*` and stratum 8.

## Time reference

Decision: for the whole campaign Monitoring is the local time reference and uses no internet NTP. Absolute UTC accuracy is not used in any measurement; latency compares stamps from different VMs, so only their agreement with Monitoring counts. Reasons and figures are in `docs/testbed.md`, "Time reference".

`chrony/setup.sh server --upstream` takes three forms:

| Value | Source line | Local line | Use |
|---|---|---|---|
| `pool` (default) | `pool ntp.ubuntu.com iburst maxsources 4` | `local stratum 10 orphan` | Outside a campaign |
| `none` | none | `local stratum 8` | Monitoring during a campaign |
| a source line, such as `server 10.20.0.10 iburst` | that line | `local stratum 10 orphan` | The field hub, `field/prepare-hub.sh` |

Every configuration has `logdir /var/log/chrony` and `log tracking statistics`. chronyd then writes `tracking.log`, one line per clock update, and `statistics.log`. The orchestrator reads `tracking.log` to check each run's window, see `experiments/README.md`. The chrony package's `/etc/logrotate.d/chrony` rotates `/var/log/chrony/*.log` and runs `chronyc cyclelogs`. On Ubuntu the package creates `/var/log/chrony` as `_chrony:_chrony` mode 0750, so the orchestrator user, which reads `tracking.log` over SSH without sudo, cannot open it. `setup.sh` (client and server) sets the folder to 0755 when it is not already, and creates it when it is missing; the log files themselves are 0644. `verify.sh` on Edge, Fog, Cloud and the router checks that others have `r-x` on the folder and `r` on `tracking.log` (`chrony-log-readable`). Run `setup.sh` again if a package upgrade resets the folder. Running `setup.sh` again with the same options renders the same file; it then prints `unchanged` and does not restart chrony. Pass the same options as before, for example `--upstream none` on Monitoring: the file is rendered from the options, not merged with the old one.

`--initial-step`, only with `none`, steps the clock once from the pool with `chronyd -q` after the new configuration is in place. The pool never enters `chrony.conf`. Use it at setup, when the clock is off by more than a few seconds, not during a campaign. The client configuration does not change.
5. Access VM: see below.
6. Each VM: `sudo bash infra/firewall-role.sh <role>`. This removes the temporary SSH rule, so have the VPN working first.
7. Router: `router/setup-router.sh`.
8. Brokers: `broker/README.md`. Stacks: `compose/README.md`.
9. Each VM: `bash infra/verify.sh`. Start `iperf3 -s -D` on Fog and Cloud first, or pass `--no-iperf`.

## Docker image store

Docker 29 makes the containerd image store (`containerd-snapshotter`) the default on a fresh install. cAdvisor v0.49.1 cannot find the read-write layer of a container in that store (`failed to identify the read-write layer ID ... /var/lib/docker/image/overlayfs/layerdb/mounts/<id>/mount-id: no such file or directory`), so it exports no CPU or memory series per container and the orchestrator records a `container_series` gap. `prepare.sh` therefore merges `"features": {"containerd-snapshotter": false}` into `/etc/docker/daemon.json`, keeping every key already there (`log-driver` `json-file` and `log-opts` `max-size` 10m, `max-file` 3 are added only when missing), and restarts Docker when it is running and the file changed. The storage driver is then `overlay2`. Images built under the containerd store are not listed after the switch, so build the stacks again. `verify.sh` checks `docker info` for `overlay2` on Edge, Fog and Cloud.

## Orchestrator textfile on Monitoring

`prepare.sh` creates `/var/lib/node_exporter/textfile_collector` as `root:node_exporter 0755`, so the orchestrator, which runs as `ssh.user`, cannot write `agri_orchestrator.prom`. `textfile-writer.sh --user <name> [--group <group>]` makes the folder `root:<group>` mode 2775 and adds the user to the group; the group defaults to the user's primary group. node_exporter reads it through the other bits (`r-x`), and the orchestrator writes its file with mode 0644. A later `prepare.sh` keeps an existing folder as it is. `verify.sh` on Monitoring checks for `root:<group> 2775`, with a group other than `root` and `node_exporter`.

## NSX Edge gateway, by hand

Documented in `docs/testbed.md`: SNAT mgmt-net; DNAT 195.155.128.158:9443 to 10.20.0.10:443 (panel on Monitoring, external 443 is another server); DNAT 8883 to 10.20.0.11:8883; DNAT UDP 51820 to the access host.

## Firewall

`firewall-role.sh <access|monitoring|cloud|fog|router|edge> [--also-ssh-from IP] [--inventory FILE] [--dry-run]`

Addresses come from the inventory. Rules go by source network, never by interface name.

| Rule | Roles | Source |
|---|---|---|
| SSH 22 | All except the access host | Access host 10.20.0.5 and Monitoring 10.20.0.10 (Monitoring itself: access host only). Addresses come from the inventory |
| SSH 22, UDP 51820 | Access host | VPN 10.30.0.0/24 and Monitoring, any |
| node_exporter 9100 | All | Monitoring 10.20.0.10. Monitoring also from its own Prometheus container, `monitor_docker_cidr` 172.28.0.0/24, the network in `monitor/docker-compose.yml` |
| cAdvisor 9111 | Cloud, Fog, Edge | Monitoring |
| MQTT 1883 | Fog | field-net |
| Monitor listener 1884 | Fog | Monitoring |
| TLS 8883 | Cloud | Any, through DNAT on the NSX Edge gateway, protected by the broker |
| 443, 80, UDP 123 | Monitoring | Any, any, mgmt-net |
| iperf3 5201 | Fog TCP from field-net, Cloud TCP and UDP from wan-a | For `verify.sh`, `router/validate-profiles.sh` |
| Routed wan-a and wan-b | Router | Both directions |

Published Docker ports bypass ufw, because DNAT happens before the INPUT chain. For those ports the script writes one block into `/etc/ufw/after.rules`:

```
*filter
:DOCKER-USER - [0:0]
-A DOCKER-USER -p tcp -m conntrack --ctorigdstport 9111 --ctdir ORIGINAL ! --ctorigsrc 10.20.0.10/32 -j DROP
-A DOCKER-USER -j RETURN
COMMIT
```

`--ctorigdstport` matches the host port before DNAT, and `--ctdir ORIGINAL` leaves replies alone. The specification names 9111. The same rule also covers every other port published on the mgmt address, because they would otherwise be open to all of mgmt-net and the VPN: Fog 1884, and metrics 9108, 9109, 9110, 9234. The list is `published_mgmt_ports` in the inventory, and a test compares it with the compose files. Broker ports on field-net and wan-b are bound to those addresses and are not in the block.

The block is written once between markers. A second run with the same content does nothing and does not reload ufw. Another role replaces it.

### SSH from the orchestrator

The orchestrator runs on Monitoring and manages the other VMs over SSH directly, so SSH is allowed from the access VM and the Monitoring VM. The reason is in `docs/testbed.md`. `--also-ssh-from` stays available for special cases.

## Access

Management access uses WireGuard because the environment is moving to NSX-T, and NSX-T has no SSL VPN.

`access/` works on any VM, nothing in it depends on the role. To install it on Monitoring when the quota is short, remove the `access` VM from `vms` in the inventory and set `access_host: monitoring`. The firewall rules and the quota follow.

```
sudo bash infra/access/setup-access.sh [--mgmt-if IF]
bash infra/access/gen-client-key.sh <name>
sudo bash infra/access/add-peer.sh <name> <public key> 10.30.0.<n>
```

`setup-access.sh` keeps an existing server key and `wg0.conf`. `gen-client-key.sh` runs on the client: the private key stays there, only the public key goes to the server. `add-peer.sh` is idempotent. `client.conf.example` is the client configuration; `AllowedIPs` holds only mgmt-net and the VPN, so hub MQTT does not use the tunnel. VPN clients are NATed into mgmt-net, so NSX-T needs no static route, and other VMs see them as the access host. The repository holds only `.example` files.

## Edge VMs

`edge-new.sh <k> [--out DIR] [--update-inventory] [--apply] [--dry-run]`

`edge<k>` gets mgmt 10.20.0.(20+k) and field-net 10.10.1.(10+k), up to k = 234. Files go to `infra/out/edge<k>/`: `hostname`, `netplan/60-agri-iot.yaml`, `edge.env`. `--update-inventory` raises `edges.count` and regenerates the targets, on the admin checkout. `--apply` on the new VM sets the host name, installs `/etc/agri-iot/edge.env` and netplan, and creates the vsensors data directory. The script prints the `broker/add-user.sh` lines for the Fog VM.

Device ids `vs-edge<k>-<nnnn>` and raw prefix `raw/agri/edge<k>` follow from `EDGE_ID`. Nothing else names an Edge VM.

## Quota

`quota.sh [--edges N] [--vcpu V --ram-gb R --disk-gb D]`

With the access VM: vCPU 10+N, RAM 18+N GB, disk 150+20N GB. With `access_host: monitoring` and no access VM it is one VM less. Exit 1 when a limit is exceeded.

## Prometheus targets

`prometheus/gen-targets.sh [--edges N] [--out-dir DIR] [--dry-run]` writes one file per job into `prometheus/targets/`, read by `monitor/prometheus/prometheus.yml` as `/etc/prometheus/targets/<job>.json`. Labels: `vm`, `role`. It also writes `monitor/app/topology.json` (into `--out-dir` when given): nodes by layer, links, targets per job and the placement table, read by the panel's state model. The committed files match the inventory, and tests keep them so.

| Job | VMs | Port |
|---|---|---|
| `node` | All | 9100 |
| `cadvisor` | Fog, Cloud, Edge | 9111 |
| `mosquitto-exporter` | Fog, Cloud | 9234 |
| `decision` | Fog, Cloud, Edge | 9108 |
| `gateway` | Fog, Edge | 9110 |
| `vsensors` | Edge | 9109 |
| `nodewatch` | `field_hub.nodewatch_address`, empty by default | 9112 |

Targets of services that the current placement does not run show `up=0`. That is expected, and queries have to allow for it.

## Tests

Linux: `python3.12 tools/run_tests.py infra`

Windows: `py -3.12 tools\run_tests.py infra`

No Docker, no VM. Scripts run through bash, with fake `docker`, `ufw` and `wg` on `PATH` where they would change something. A visible skip remains when bash is missing. `docker compose config` runs only when Docker is present, and always in CI.
