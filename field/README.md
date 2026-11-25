# field

Scripts for the hub laptop: Ubuntu 24.04 amd64, the Fog stack (`infra/compose/hub`), access point, faults, WAN counter. `docs/field-system.md` has the system and the manual steps. `experiments/` drives these scripts during a run.

| File | Purpose |
|---|---|
| `prepare-hub.sh` | Prepares the laptop. Idempotent, `--dry-run` |
| `switch-mode.sh` | Applies a mode to the hub stack through `infra/compose/switch-placement.sh` |
| `node-config.sh` | Publishes the retained run-time configuration of a node: mode, TLS, stimulus |
| `fault.sh` | Injects a WAN, hub or node fault and always restores it |
| `wan-counter.sh` | Counts bytes between hub and Cloud, and tunnel bytes separately |
| `templates/` | hostapd, dnsmasq, systemd-networkd, NetworkManager, logind, Docker drop-in |
| `lib/common.sh` | Shared shell helpers |

## Access point: hostapd and dnsmasq, not NetworkManager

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
| 6 | `agri-field`, WPA2, 2.4 GHz, channel 6 unless given, country TR. 802.11n at 20 MHz only (empty `ht_capab`), management frame protection off (`ieee80211w=0`). File mode 0600 |
| 7 | DHCP on Wi-Fi only, fixed leases when the MAC is given. The firmware prints the MAC on the serial port, so the first run can omit them |
| 8 | `infra/chrony/setup.sh server --allow 192.168.50.0/24 --upstream "server 10.20.0.10 iburst"`. The hub takes its time from Monitoring through the tunnel and serves the nodes. Its `local stratum 10 orphan` keeps serving them when the tunnel is down |
| 9 | `infra/firewall-role.sh hub`, then `ufw --force enable` |
| 10 | Docker drop-in; `wg-quick@wg0` if `/etc/wireguard/wg0.conf` exists, otherwise it names the manual step |
| 11 | With `--orchestrator-user NAME`: `/etc/sudoers.d/agri-field-iw`, mode 0440, checked with `visudo -c` before it is installed. NAME may run without a password only `/usr/sbin/iw dev <wifi> set txpower fixed *`, `set txpower auto` and `station dump`, for the weak Wi-Fi runs of F1. Without the option nothing is written |

Before step 1 the script stops when a file under `/etc/netplan` lists the Wi-Fi interface under `wifis:`, because netplan would then start `wpa_supplicant` on it. `docs/field-runbook.md` has the order of the whole setup.

The Wi-Fi password comes from `--psk-file`, one line, 8 to 63 characters from a safe set so it can pass through the template. It is never printed. A later run without the file keeps the installed password. Unchanged files are not rewritten and their services are not restarted. `--skip-base` skips steps 1 and 8.

## switch-mode.sh

```
field/switch-mode.sh <edge|fog|cloud> [--tls on|off] [--metrics] [--reset-state] [--no-up] [--wait] [--set KEY=VALUE]... [--dry-run]
```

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
sudo field/fault.sh <wan|hub|node> <seconds|30s|2m|10m> [--cloud-address ADDR] [--cloud-port PORT] [--log FILE] [--dry-run]
```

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
sudo field/wan-counter.sh start <run_id> [--force] [--cloud-address ADDR] [--cloud-port PORT] [--wg-port PORT] [--dir DIR] [--dry-run]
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

The fault chain has priority -20 and the counter -10, so packets dropped by a WAN fault are not counted as sent. The Cloud rules match TCP on the public address and the management rules match UDP, so a packet is never in both columns, although both go to the same NSX address.

## Environment

| Variable | Default | Used by |
|---|---|---|
| `HUB_ENV_FILE` | `infra/compose/hub/.env` | `UPSTREAM_MQTT_HOST`, `UPSTREAM_MQTT_PORT`, `FIELD_STATUS_MQTT_PASSWORD` |
| `COMPOSE_DIR` | `infra/compose` | All |
| `FIELD_DATA_DIR` | `/var/lib/agri-iot/field` | `wan-counter.sh` |
| `FAULT_LOG`, `FAULT_STATE_DIR` | `/var/log/agri-iot/fault.log`, `/run/agri-iot` | `fault.sh` |
| `FIELD_ROOT` | empty | Prefix for files `prepare-hub.sh` installs, for tests |
| `WG_PORT` | 51820 | `wan-counter.sh` |

## Tests

Linux: `python3.12 tools/run_tests.py field`

Windows: `py -3.12 tools\run_tests.py field`

The tests run the real scripts through bash with fake `nft`, `docker`, `ufw`, `systemctl`, `mosquitto_pub`, `sleep` and `id` first on `PATH`. They skip visibly when bash is missing. They prove the command sequences and the file contents, not the behaviour of real nftables, hostapd, Docker or Wi-Fi hardware.
