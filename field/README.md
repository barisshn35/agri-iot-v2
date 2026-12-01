# field

Scripts for the hub: Ubuntu Server 24.04 amd64, the Fog stack (`infra/compose/hub`), the field access point, faults, counters, hub energy. `docs/field-system.md` has the system and the manual steps, `docs/field-runbook.md` the order of work. `experiments/` drives these scripts during a run.

| File | Purpose |
|---|---|
| `prepare-hub.sh` | Prepares the hub. Idempotent, prints every step, `--dry-run` |
| `ap-mikrotik.sh` | The MikroTik backend over SSH: `ready`, `stations`, `leases`, `txpower-get`, `txpower-set DBM`, `txpower-default` |
| `mikrotik/` | RouterOS script example, its renderer and the `mikrotik.conf` example (`mikrotik/README.md`) |
| `hub-power.py` | Hub power every second from the battery and RAPL: `record`, `show`, `battery`, `sources` |
| `cpu-governor.sh` | Sets the CPU frequency governor and prints the previous one |
| `soak.sh`, `soak_report.py` | Night soak test with hub, MikroTik and nodes, one-page report |
| `check-firewall.sh` | Checks the firewall in place on the hub, and probes it from the LAN and from Monitoring |
| `switch-mode.sh` | Applies a mode to the hub stack through `infra/compose/switch-placement.sh` |
| `node-config.sh` | Publishes the retained run-time configuration of a node: mode, TLS, stimulus |
| `fault.sh` | Injects a WAN, hub or node fault and always restores it |
| `wan-counter.sh` | Counts bytes between hub and Cloud, and tunnel bytes separately |
| `templates/` | netplan, sysctl, GRUB console blanking, RAPL udev rule, Docker drop-ins; hostapd, dnsmasq, systemd-networkd, NetworkManager and logind for the fallback |
| `lib/` | Shared shell helpers, the one-NIC steps of `prepare-hub.sh`, campaign mode, RAPL |

## field_ap

`experiments/env-field.yml` names the access point with `field_ap`. The orchestrator reaches it through one interface with four capabilities; a capability that a backend lacks stops the campaign before any run with a clear error.

| Capability | `hostapd` | `mikrotik` | `external` |
|---|---|---|---|
| Ready | The checks of the old path, no extra command | `ap-mikrotik.sh ready`: identity and `wlan1` running. Unreachable before a run: the run does not start | `ip -4 addr show dev <field_if> up` has 192.168.50.1 |
| Stations, uplink RSSI | `iw dev <wifi> station dump` | `ap-mikrotik.sh stations`: registration table, `signal-strength`, `tx-rate`, `rx-rate`, `uptime`, `source: mikrotik`. Unreachable in the window: a warning, the sample is marked, the run goes on | None: `wifi_link.uplink_measured: false` |
| Transmit power | `iw ... set txpower fixed`, back to `auto` | `tx-power-mode=all-rates-fixed tx-power=<dBm>`, back to `default` | None: `weak_method: txpower` is refused |
| Wi-Fi bytes | Interface counters of the Wi-Fi card | nftables counters on the node addresses in `wan-counter.sh` | Same as `mikrotik` |

The transmit power goes back to its default at the end of a run, after an error, on Ctrl-C (`reset_testbed`) and in a `finally` around the campaign. A killed orchestrator cannot do that: run `bash field/ap-mikrotik.sh txpower-default` on the hub, and the next campaign checks it before it starts.

## hostapd fallback

The rest of this section is the old self-hosted access point, kept for a TP-Link Archer T3U Plus USB adapter on a hub with a free port. The campaign uses the MikroTik.

### Access point: hostapd and dnsmasq, not NetworkManager

| Point | hostapd + dnsmasq | NetworkManager hotspot |
|---|---|---|
| NAT | No NAT unless added | `ipv4.method shared` adds masquerade and its own firewall rules. The field network must have no path to the internet. `manual` gives no DHCP, so dnsmasq is needed anyway |
| Fixed settings | Channel, country, WPA2 and SSID are lines in a file in this repository, compared byte for byte for idempotence | Stored in connection profiles, with defaults that change between versions |
| Fixed leases | `dhcp-host` lines; N1 .10, N2 .11. No DNS (`port=0`), no gateway option | Needs a separate dnsmasq configuration folder and the same lines |
| Testable without hardware | Files can be rendered and checked | Needs a running daemon |
| Cost | The laptop may run NetworkManager for its uplink, so it must leave the Wi-Fi interface alone. `prepare-hub.sh` writes `unmanaged-devices`. systemd-networkd holds the address and hostapd must start with the interface free | |

`port=0` turns off the DNS part of dnsmasq, so it does not fight `systemd-resolved` on port 53. Nodes use addresses only. Docker sets `ip_forward=1`, so "no NAT" alone does not close the path: `firewall-role.sh hub` keeps `deny routed`, adds `route deny` from Wi-Fi to the uplink, and writes no masquerade rule.

The address must exist before Docker starts, because the stack publishes on `192.168.50.1` and on the VPN address. `prepare-hub.sh` installs a drop-in that orders Docker after `systemd-networkd`, `hostapd` and `wg-quick@wg0`. A container with `unless-stopped` that fails to bind at boot is not retried.

## prepare-hub.sh

### One NIC, `--field-ap mikrotik` or `external`

```
sudo field/prepare-hub.sh --field-ap mikrotik --field-if enp3s0 --ssh-pubkey-file ~/.ssh/id_ed25519.pub --orchestrator-user agri --campaign-mode on --apply-network
```

| Step | Action |
|---|---|
| 1 | `infra/template/prepare.sh`: Docker, node_exporter, UTC, key-only SSH |
| 2 | nftables, mosquitto-clients, wireguard-tools, conntrack, openssh-client. No hostapd, no dnsmasq; both are disabled when an older setup left them on |
| 3 | Lid and sleep actions ignored, sleep, suspend, hibernate and hybrid-sleep masked, `consoleblank=60` through `/etc/default/grub.d` (after the next reboot) |
| 4 | avahi-daemon disabled and masked |
| 5 | `/etc/netplan/60-agri-field.yaml`: 192.168.50.1/24, default via 192.168.50.254, DNS 1.1.1.1 and 9.9.9.9, no DHCP, `accept-ra: false`; cloud-init network config off; `/etc/sysctl.d/60-agri-field.conf`: IPv6 off and `send_redirects` 0 on the port. `netplan apply` only with `--apply-network`, at the console |
| 6 | chrony as in the fallback: client of Monitoring, server for 192.168.50.0/24 |
| 7 | `infra/firewall-role.sh hub --field-ap ... --field-if ... --cloud-address <UPSTREAM_MQTT_HOST>`, then `ufw --force enable` |
| 8 | Docker after `network-online.target` and `wg-quick@wg0` |
| 9 | RAPL: group `agri-power`, the orchestrator user in it, a udev rule that gives only `energy_uj` of the `intel-rapl:*` zones mode 0440 to that group. Intel and AMD use the same powercap path. Skipped when the machine has no zone |
| 10 | With `--orchestrator-user NAME`: `/etc/sudoers.d/agri-field`, mode 0440, checked with `visudo -c` before it is installed. NAME may run without a password only `<repo>/field/fault.sh`, `<repo>/field/wan-counter.sh` and `<repo>/field/cpu-governor.sh`, absolute paths of this checkout; no `pkill`. `hub_repo_dir` in `env-field.yml` must point to the same checkout. Without the option nothing is written |
| 11 | `--campaign-mode on`: `Automatic-Reboot "false"`, no unattended upgrade, `apt-daily-upgrade.timer` masked, needrestart only lists services. `off` removes these |

The node addresses are not given here: they live in `experiments/env-field.yml` and on the MikroTik. The script stops when the inventory puts a node address inside the DHCP pool.

### hostapd fallback

```
sudo field/prepare-hub.sh --wifi-if wlp2s0 --uplink-if enp3s0 --psk-file /root/agri-field.psk \
     --n1-mac aa:bb:cc:dd:ee:01 --n2-mac aa:bb:cc:dd:ee:02 --ssh-pubkey-file ~/.ssh/id_ed25519.pub --orchestrator-user agri
```

| Step | Action |
|---|---|
| 1 | `infra/template/prepare.sh`: Docker, node_exporter, UTC, key-only SSH |
| 2 | hostapd, dnsmasq, nftables, mosquitto-clients, wireguard-tools, iw. When dnsmasq is missing, its configuration is written first, so the package starts with `port=0` |
| 3 | Lid and sleep actions ignored, sleep targets masked |
| 4, 5 | NetworkManager leaves the Wi-Fi interface alone, 192.168.50.1/24 by systemd-networkd |
| 6 | SSID from `FIELD_SSID` in `infra/compose/hub/.env`, WPA2, 2.4 GHz, channel 6 unless given, country TR. 802.11n at 20 MHz only (empty `ht_capab`), management frame protection off (`ieee80211w=0`). File mode 0600 |
| 7 | DHCP on Wi-Fi only, fixed leases when the MAC is given. The firmware prints the MAC on the serial port, so the first run can omit them |
| 8 | `infra/chrony/setup.sh server --allow 192.168.50.0/24 --upstream "server 10.20.0.10 iburst"`. The hub takes its time from Monitoring through the tunnel and serves the nodes. Its `local stratum 10 orphan` keeps serving them when the tunnel is down |
| 9 | `infra/firewall-role.sh hub`, then `ufw --force enable` |
| 10 | Docker drop-in; `wg-quick@wg0` if `/etc/wireguard/wg0.conf` exists, otherwise it names the manual step |
| 11 | With `--orchestrator-user NAME`: `/etc/sudoers.d/agri-field-iw`, mode 0440, checked with `visudo -c` before it is installed. NAME may run without a password only `/usr/sbin/iw dev <wifi> set txpower fixed *`, `set txpower auto` and `station dump`, for the weak Wi-Fi runs of F1. Without the option nothing is written |

`--campaign-mode on|off` works here too. Before step 1 the script stops when a file under `/etc/netplan` lists the Wi-Fi interface under `wifis:`, because netplan would then start `wpa_supplicant` on it. `docs/field-runbook.md` has the order of the whole setup.

The SSID comes from `FIELD_SSID` in `infra/compose/hub/.env` (`HUB_ENV_FILE`). It has no default: an empty value stops a real run, and a dry run shows `<FIELD_SSID>` with a warning. It must be the same as `WIFI_SSID` in `firmware/include/secrets.h`, otherwise the nodes do not join. At most 32 characters from letters, digits, space and `._~@%+=:,-`. The Wi-Fi password comes from `--psk-file`, one line, 8 to 63 characters from a safe set so it can pass through the template. It is never printed. A later run without the file keeps the installed password. Unchanged files are not rewritten and their services are not restarted. `--skip-base` skips steps 1 and 8.

## switch-mode.sh

```
field/switch-mode.sh <edge|fog|cloud> [--tls on|off] [--hub-profile full|constrained] [--metrics] [--reset-state] [--no-up] [--wait] [--set KEY=VALUE]... [--dry-run]
```

`--hub-profile constrained` writes `HUB_PROFILE=constrained` to `infra/compose/hub/profile.env` (ignored by git), and `compose.sh --vm hub` then adds `docker-compose.constrained.yml`: mosquitto, gateway, decision and nodewatch get `cpus: 0.5` and `mem_limit: 512m`, a small gateway. `full` writes the default back. The file outlives the command, so the restart after a `hub` fault keeps the limits. The orchestrator passes the flag only when `env-field.yml` has `hub_profile`; `meta.json` records `hub_profile`, and the analysis reports these runs in their own tables, such as `field_f1_desktop_constrained`.

Calls `switch-placement.sh <mode> --vm hub --net-profile clear --set DEVICE_FILTER=n1`, so `placement.tsv` stays the only table.

| Mode | Hub services |
|---|---|
| `edge` | mosquitto, gateway, nodewatch. The hub decision service is stopped and removed |
| `fog` | mosquitto, gateway, decision, nodewatch |
| `cloud` | mosquitto, gateway, nodewatch. Needs `UPSTREAM_MQTT_HOST` in `infra/compose/hub/.env` |

`DEVICE_FILTER=n1` limits only the decision service. N2 has no soil sensor and sends no `soil_moisture`, so it never gets a rule decision, and it gets no anomaly score either. The gateway does not take the variable, so N2 readings, power and heartbeats still flow.

The hub stack is the same for both TLS states: 1883 and 8883 stay open with the same users and ACL. The node mode comes from `node-config.sh`. The printed `pio` commands are for the fixed builds of the flash path, and `--tls` only selects the printed environment.

## node-config.sh

```
field/node-config.sh <n1|n2> --arch <edge|fog|cloud> --tls <on|off> [--stimulus EPOCH:PERIOD_S:DRY_S:DRY_PCT:WET_PCT] [--run-id ID] [--dry-run]
field/node-config.sh <n1|n2> --clear [--dry-run]
```

Publishes a retained QoS 1 message on `field/config/<device>` to 127.0.0.1:1883 as user `hub`, password `FIELD_STATUS_MQTT_PASSWORD` from `infra/compose/hub/.env`, passed in a temporary configuration file and never on the command line. `cfg` is the first 12 hex digits of the SHA-256 of device, run id and settings, so every run gets a new one and the node restarts into a fresh boot. Standard output has `device=<n> cfg=<id>` and `payload=<json>`. `--clear` removes the retained message. Exit codes: 0 published, 1 publish failed or no password, 2 arguments.

## fault.sh

```
sudo field/fault.sh <wan|hub|node> <seconds|30s|2m|10m> [--cloud-address ADDR] [--cloud-port PORT] [--block-all] [--verify --node NAME=IP...] [--log FILE] [--dry-run]
sudo field/fault.sh stop [--dry-run]
```

On a one-NIC hub the orchestrator adds `--block-all --verify --node n1=<ip> --node n2=<ip>` to the WAN fault: TCP and ICMP to and from the Cloud address are dropped. UDP to the Cloud is not dropped, so the WireGuard tunnel to Monitoring stays up even when its endpoint is the Cloud address. The endpoint comes from `wg show wg0 endpoints`, or from the `Endpoint` line of `/etc/wireguard/wg0.conf` when the tunnel shows none; when it is the Cloud address, explicit `udp dport`/`udp sport` accept rules for that address and port come before the drops. Three lines record the check: `verify moment=down` after the cut, `verify moment=mid` halfway, `verify moment=up` after the restore, each with `cloud_tcp=<blocked|open> nodes=n1,n2 wg=<up|down|unknown>`. `cloud_tcp` is a 4 s TCP connect to the Cloud broker from the hub; `nodes` are the node addresses with an established `conntrack` entry to 1883 or 8883; `wg=up` means a WireGuard handshake in the last 180 s. The run is invalid unless `cloud_tcp` is blocked at down and mid and open at up, both nodes are connected and `wg=up` at every moment. The analysis also flags `monitoring_lost_hub` when the Monitoring capture of the hub broker disconnected during a WAN fault. The field LAN is never cut.

`fault.sh stop` sends TERM to the fault named in `/run/agri-iot/fault`; the orchestrator uses it when a fault does not end in time, so the sudoers rule needs no `pkill`.

| Fault | Action | Status message |
|---|---|---|
| `wan` | nftables table `agri_fault` drops only Cloud address and port, TCP, in the `forward`, `output` and `input` hooks. The gateway runs in a container, so its traffic takes `forward`. The tunnel uses UDP and stays up | `wan_state` `down`, then `up` |
| `hub` | `compose.sh --vm hub stop` for all profiles, later `up -d --wait` | Only `up`, after the restart |
| `node` | Records the times and tells the operator to cut N2. With a terminal on stdin it waits for Enter before recording `down` | `wan_state` `up`, `target` `n2`, twice |

Standard output has exactly two lines, on the hub clock:

```
fault=wan state=down ts=1790000000.125
fault=wan state=up ts=1790000120.130
```

Every event goes to `${FAULT_LOG:-/var/log/agri-iot/fault.log}`, and when the hub is up to `agri/status/fieldfog` with `mosquitto_pub` on 127.0.0.1:1883, user `hub`. The password is `FIELD_STATUS_MQTT_PASSWORD` in `infra/compose/hub/.env`, passed in a temporary configuration file and never on the command line. A failed publish only warns. The contract has no field for the fault kind, so only the log file and standard output name it.

INT, TERM, HUP, QUIT and a normal end all restore. A second signal during the restore is ignored. Exit codes: 0 done, 1 runtime failure, 2 arguments, 3 another fault runs, 4 not restored (marker kept), 129, 130, 131, 143 signal, restored. SIGKILL cannot restore. The next `fault.sh wan` removes a table it finds, or use `sudo nft delete table inet agri_fault`.

## wan-counter.sh

```
sudo field/wan-counter.sh start <run_id> [--force] [--cloud-address ADDR] [--cloud-port PORT] [--wg-port PORT] [--node NAME=IP]... [--dir DIR] [--dry-run]
sudo field/wan-counter.sh stop <run_id> [--dir DIR] [--dry-run]
```

`start` loads nftables table `agri_wan_counter`, priority -10. `stop` writes `<dir>/<run_id>.csv`, default dir `/var/lib/agri-iot/field/wan-counter`, prints the same two lines and removes the table. The orchestrator maps these columns to `traffic.csv`: `cloud_tx_bytes` to `wan_tx_bytes`, `cloud_rx_bytes` to `wan_rx_bytes`, `messages` to `wan_messages`.

```
run_id,start_ts,stop_ts,cloud_address,cloud_port,cloud_tx_bytes,cloud_rx_bytes,cloud_tx_packets,cloud_rx_packets,messages,mgmt_bytes
```

| Column | Content |
|---|---|
| `cloud_tx_bytes`, `cloud_tx_packets` | Hub to Cloud address and port, IP layer, TLS included. **This is "data leaving the field"**, and it should be 0 in `edge` and `fog` |
| `cloud_rx_bytes`, `cloud_rx_packets` | Cloud to hub |
| `messages` | Uplink messages the gateway handed to its publisher in `cloud` mode: the increase of `gw_routed_messages_total` without `outcome="lost"`, read inside the container. 0 in the other modes. Empty when the counter went backwards, as after a `hub` fault, or could not be read. Messages still queued at `stop` are included |
| `mgmt_bytes` | WireGuard UDP in both directions, outer packets, so the real WAN cost of management: Prometheus scrapes, keepalive, orchestrator SSH and the Cloud capture. Never part of "data leaving the field" |

With `--node` the table also counts the traffic between the hub and the field nodes, both directions, and the row gets four more columns: `node_tx_bytes` (hub to the nodes), `node_rx_bytes` (nodes to the hub), `node_tx_packets`, `node_rx_packets`. A node message to the broker is DNATed to the container, so it is counted in `forward`; chrony and SSH to the hub in `input` and `output`. These are the Wi-Fi bytes of a one-NIC hub (`wifi_bytes_source: nft`). They count the IP layer only: no 802.11 or Ethernet headers, no ARP, no management frames, retries or beacons, so they are lower than the interface counters of the hostapd hub (`iface`). Compare the two only within one source.

The fault chain has priority -20 and the counter -10, so packets dropped by a WAN fault are not counted as sent. The Cloud rules match TCP on the public address and the management rules match UDP, so a packet is never in both columns, although both go to the same NSX address.

## ap-mikrotik.sh

```
bash field/ap-mikrotik.sh <ready|stations|leases|txpower-get|txpower-default|txpower-set DBM> [--dry-run]
```

Reads `/etc/agri/mikrotik.conf` (`MIKROTIK_CONF`), logs in with the key of the `agri-hub` user, `BatchMode`, a pinned host key, 5 s connect timeout, 15 s in all. Prints what RouterOS prints, carriage returns removed; `ready` and `txpower-get` print `key=value` lines. Exit codes: 0 done, 1 RouterOS refused the command, 2 arguments or configuration, 3 the MikroTik is unreachable.

## hub-power.py

```
python3 field/hub-power.py record --run-id ID [--interval 1] [--seconds S]
python3 field/hub-power.py show --run-id ID
python3 field/hub-power.py battery | sources
```

`record` writes `~/.local/share/agri-iot/hub-power/<ID>.csv` (`HUB_POWER_DIR`) until TERM: `ts`, `battery_w`, `battery_status`, `battery_pct`, `rapl_j`, `rapl_w`, `missing`. Battery power is `power_now`, or `current_now × voltage_now` when the battery has no `power_now`. RAPL sums the package zones `intel-rapl:N`; a counter that wraps adds `max_energy_range_uj`. `show` prints the samples and a `summary=` line with the sources, samples, mean W, total J, battery start and end, and the missing ratio. A missing source is named with its reason, for example the `agri-power` group for an unreadable `energy_uj`.

## cpu-governor.sh

`sudo field/cpu-governor.sh set performance` prints `previous=<governor> applied=performance`. The orchestrator sets `performance` at the start of a run and the previous governor back at teardown, after an error and on Ctrl-C, and keeps both in `meta.json` `cpu_governor`. Without cpufreq it prints a reason and changes nothing.

## soak.sh

```
bash field/soak.sh --hours 9 --mqtt-password-file <file> [--mqtt-host 10.30.0.2] [--mqtt-port 1883] [--mqtt-user monitor] [--interval-s 60] [--no-ap] [--out DIR]
```

Night test with the containers up and no run: subscribes to `agri/status/+` as `monitor` on the monitor listener (the field user `hub` may only write), records the hub power for the whole night, and every minute the chrony offset, `ap-mikrotik.sh ready` and the station count. In the morning `soak_report.py` writes `report.md`: disconnects (heartbeat gap above 30 s) and reconnects, `link_lost` events, reboots, the longest gap and `wifi_ps` per node; clock offset and drift; unreachable MikroTik samples; missing hub power samples. The first line says `PASS` or `CHECK` with the reasons.

## check-firewall.sh

```
sudo bash field/check-firewall.sh hub --field-if <ethernet>
bash field/check-firewall.sh probe --expect lan        on a laptop in the MikroTik LAN
bash field/check-firewall.sh probe --expect outside    on Monitoring
```

`hub` compares the DOCKER-USER chain with what `firewall-role.sh` renders, and checks ufw, the route rule, IPv6 and `send_redirects` on the port. `probe --expect lan`: 192.168.50.1 1883 and 8883 open, 10.30.0.2:1883 closed. `probe --expect outside`: 192.168.50.1 1883 and 8883 closed, 10.30.0.2:1883 (the monitor listener) open.

## Environment

| Variable | Default | Used by |
|---|---|---|
| `HUB_ENV_FILE` | `infra/compose/hub/.env` | `UPSTREAM_MQTT_HOST`, `UPSTREAM_MQTT_PORT`, `FIELD_STATUS_MQTT_PASSWORD` |
| `COMPOSE_DIR` | `infra/compose` | All |
| `FIELD_DATA_DIR` | `/var/lib/agri-iot/field` | `wan-counter.sh` |
| `FAULT_LOG`, `FAULT_STATE_DIR` | `/var/log/agri-iot/fault.log`, `/run/agri-iot` | `fault.sh` |
| `FIELD_ROOT` | empty | Prefix for files `prepare-hub.sh` installs, for tests |
| `WG_PORT` | 51820 | `wan-counter.sh` |
| `MIKROTIK_CONF` | `/etc/agri/mikrotik.conf` | `ap-mikrotik.sh` |
| `HUB_POWER_DIR`, `HUB_POWER_SYSFS` | `~/.local/share/agri-iot/hub-power`, `/sys` | `hub-power.py` |
| `CPU_GOVERNOR_SYSFS` | `/sys` | `cpu-governor.sh` |
| `FAULT_VERIFY_TIMEOUT_S` | 4 | `fault.sh --verify` |

## Tests

Linux: `python3.12 tools/run_tests.py field`

Windows: `py -3.12 tools\run_tests.py field`

The tests run the real scripts through bash with fake `nft`, `docker`, `ufw`, `systemctl`, `mosquitto_pub`, `sleep`, `id`, `ssh`, `conntrack`, `timeout` and `iptables` first on `PATH`, and `hub-power.py` on a fake sysfs. They skip visibly when bash is missing. They prove the command sequences and the file contents, not the behaviour of real nftables, hostapd, Docker or Wi-Fi hardware.
