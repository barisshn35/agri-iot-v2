# Physical field system

Two ESP32 nodes (edge), one hub near the field (fog) and the Cloud VM (cloud). The hub is a desktop PC; a MikroTik access point serves the field Wi-Fi. It serves RQ2 (component failures) and RQ3 (node energy, security, TLS cost). Physical latencies are never merged with virtual results.

## Hub

Desktop PC with Ubuntu Server 24.04 amd64 on its own WD Purple HDD, one Ethernet port, no Wi-Fi card, running the same images as Fog (`infra/compose/hub`). For the extra energy experiment an HP Victus laptop takes its place, booted from a USB stick with the same hub identity; the two are never on at the same time (`docs/field-runbook.md`).

| Item | Value |
|---|---|
| Access point | MikroTik hAP lite RB941-2nD, RouterOS 7 `wireless`: 2.4 GHz, 20 MHz, fixed channel, WPA2-AES, WPS off (`field/mikrotik/README.md`) |
| `field_ap` | `mikrotik` for the campaign; `external` for any other access point the hub cannot manage; `hostapd` is the old self-hosted access point, kept as a fallback |
| Field network | 192.168.50.0/24: MikroTik .254 (gateway, DHCP pool .100 to .150), hub .1 static by netplan, N1 .10 and N2 .11 as static leases by MAC |
| Internet | The hub only, through the MikroTik and the home modem (double NAT). The MikroTik forwards nothing else from the LAN to the WAN, so the nodes have no internet |
| Interface | One Ethernet port for the nodes, the internet and WireGuard. IPv6 off on it, `send_redirects` 0 |
| Time | chrony client of Monitoring over the tunnel, and server for the nodes and the MikroTik, `allow 192.168.50.0/24`. `local stratum 10 orphan` keeps serving the LAN when the tunnel is down |
| Broker | `192.168.50.1:1883` user and password, `192.168.50.1:8883` TLS, `10.30.0.2:1883` monitor listener (container port 1884) |
| Firewall | Inbound closed except 1883, 8883, 123 and SSH from 192.168.50.0/24 on the Ethernet port, and SSH and the monitoring ports from Monitoring on `wg0`. DOCKER-USER repeats it for the published ports, whatever the destination address: 1883 and 8883 only in on the Ethernet port from the field network, 1884 only on `wg0`, nothing else from the Ethernet port to a container. `deny routed`, with one route rule: the gateway container (`br-agri-hub`) to the Cloud broker on 8883 |
| Power | Sleep, suspend, hibernate and hybrid sleep masked, lid close ignored, console blanking after 60 s, avahi off; `--campaign-mode on` stops unattended upgrades and automatic reboots |
| Hub energy | `field/hub-power.py`: battery and RAPL every second during a run, `meta.json` `hub_power` |

Only the hub connects to the cloud (NSX DNAT 8883, TLS). The hub broker has no bridge: the `gateway` container is an MQTT client of the Cloud broker, and its traffic leaves through the host FORWARD chain and masquerade.

## Nodes

| Node | Role | Hardware |
|---|---|---|
| N1 | `field` | Soil moisture GPIO34 (10 cm), GPIO35 (30 cm), DS18B20 GPIO4, YF-S401 GPIO27, D4184 MOSFET GPIO26 to 5 V pump, INA219 on I2C GPIO21/22 at 0x40 |
| N2 | `climate` | BME280 at 0x76 or 0x77, BH1750 at 0x23, optional INA219 at 0x40. Optional rain sensor AO GPIO34 and DO GPIO25, not fitted in the testbed, `rain` is then not sent |

Build flags: `NODE_ROLE=field|climate`, `MODE=edge|fog|cloud`, `MQTT_TLS=off|on`, `RUNTIME_CONFIG=on|off`. With the run-time images `field` and `climate`, mode, TLS and the stimulus come from the retained hub topic `field/config/<device>` and survive a reboot in NVS; `firmware/README.md` has the details. `t_actuator` is the moment the flow starts.

| MODE | Behaviour |
|---|---|
| `edge` | Rule on the node with the decision service thresholds; sends summaries and sparse values; irrigation continues without hub or WAN |
| `fog`, `cloud` | Raw data to the hub broker; acts on commands; the pump closes when the connection is lost |

Nodes connect only to the hub broker in every mode.

## Field experiments

| Matrix | Factors | Runs | Measures |
|---|---|---|---|
| `field-f1.yml` | architecture {edge, fog, cloud} × TLS {off, on}, 3 × 15 min | 18 | N1 energy, latency, Wi-Fi and WAN bytes, data leaving the field |
| `field-f2.yml` | fault {wan, hub, node N2} × architecture, fault 2 min (wan also 10 min), 3 repetitions | 36 | decisions during the fault, pump state, data loss, detection and recovery time |
| `field-laptop-energy.yml` | architecture, TLS off, normal Wi-Fi, 3 repetitions, `hub_label: laptop` | 9 | hub energy on battery; reported apart from the main campaign |

| Fault | One-NIC hub (`mikrotik`, `external`) | hostapd |
|---|---|---|
| `wan` | TCP and ICMP to and from the Cloud address dropped by nftables; WireGuard UDP stays open, also when its endpoint is the Cloud address, so the field LAN, the tunnel and SSH stay up. `--verify` records `cloud_tcp`, the nodes connected to the hub broker and `wg` (handshake in the last 180 s) at the start, halfway and at the end, in `meta.json` `fault.verify`; a mismatch or `wg` not up makes the run invalid | Cloud address and port, TCP |
| `hub` | The hub stack stops. The access point stays up, so the nodes keep Wi-Fi and lose only the broker | The same |
| `node` | The operator cuts N2 | The same |

The orchestrator field target runs on the Monitoring VM and reaches the hub over SSH through the WireGuard tunnel. `experiments/README.md`, section "Field target", has the commands and the data layout.

"Data leaving the field" is only traffic between the hub and Cloud:8883, `wan_tx_bytes` in `traffic.csv`. Tunnel traffic is a separate column, `mgmt_bytes`.

## Scripts

`field/README.md` describes `prepare-hub.sh`, `switch-mode.sh`, `fault.sh` and `wan-counter.sh`, and why hostapd and dnsmasq were chosen over NetworkManager.

## Manual steps

Nothing here connects by itself. The operator does these, in this order.

### Certificates and users

On the admin machine:

```
broker/gen-server-cert.sh hub --san hub.agri-field --san 192.168.50.1
broker/gen-server-cert.sh cloud --san <public NSX address>
```

The firmware connects to `192.168.50.1` and verifies the name `hub.agri-field`, because IP SAN matching in mbedTLS is unverified. Copy `broker/hub/secrets/certs/` to the hub. Then create the hub users listed in `broker/README.md`. `fault.sh` uses user `hub`; put its password in `FIELD_STATUS_MQTT_PASSWORD` in `infra/compose/hub/.env`.

### Hub WireGuard keys

1. On the hub: `infra/access/gen-client-key.sh hub`. The private key stays on the hub, and it prints the public key.
2. On the access VM: `sudo infra/access/add-peer.sh hub <public key> 10.30.0.2`.
3. On the hub: `sudo cp infra/access/hub.conf.example /etc/wireguard/wg0.conf`, then fill `PrivateKey`, the server `PublicKey`, and `Endpoint = <public NSX address>:51820`. Use an IP address for `Endpoint`, so the interface comes up without DNS.
4. Check that the uplink network does not overlap 10.20.0.0/24 or 10.30.0.0/24.
5. `sudo systemctl enable --now wg-quick@wg0`. `ip route` must still show the default route on the uplink.

### Access VM forwarding rules

```
sudo infra/access/forward-hub.sh --mgmt-if ens160
sudo ufw status numbered
```

Eight `route allow` rules must appear, all from 10.20.0.10 to 10.30.0.2: 22, 9100, 1883, 9108, 9110, 9111, 9112, 9234. `sudo iptables -S ufw-before-forward | head -4` must show the rules for 10.30.0.2: `ESTABLISHED,RELATED` accepted, UDP 123 to 10.20.0.10 accepted, everything else dropped. The script writes them once to `/etc/ufw/before.rules`, ahead of the stock rules. `ufw-before-input` holds the same rules without the UDP 123 exception, so the hub can open no connection to the access VM itself. With `access_host: monitoring` the script writes only these rules, with the exception on the input chain for 10.30.0.1. The hub filters on 10.30.0.1 and no static route is rendered. In that case add `--allow 10.30.0.2/32` to `infra/chrony/setup.sh server` on Monitoring, because the hub then arrives with its VPN address and not through NAT.

### Monitoring static route

The netplan template holds the persistent route 10.30.0.0/24 via 10.20.0.5. Install it on the Monitoring VM:

```
bash infra/netplan/render.sh monitoring
sudo infra/netplan/install.sh infra/out/netplan/monitoring.yaml
ip route get 10.30.0.2
```

The last line must show `via 10.20.0.5`. Then regenerate targets if the inventory changed (`infra/prometheus/gen-targets.sh`) and set `HUB_MQTT_*` in `monitor/.env`.

### Hub

```
sudo field/prepare-hub.sh --field-ap mikrotik --field-if <ethernet> --ssh-pubkey-file <key> --orchestrator-user <user> --campaign-mode on --apply-network
cp infra/compose/hub/.env.example infra/compose/hub/.env
```

Run it at the console: `--apply-network` moves the Ethernet port to 192.168.50.1/24, and an SSH session over it may drop. The fallback with the hub as access point is `prepare-hub.sh --wifi-if <wifi> --uplink-if <uplink> --psk-file <file> --n1-mac <mac> --n2-mac <mac>`.

Fill the passwords and `UPSTREAM_MQTT_HOST` with the public NSX address, not 10.20.0.11. The uplink must leave the tunnel out of the MQTT path, and `wan-counter.sh` counts this address.

### Before a campaign

- Flash `field` on N1 and `climate` on N2 once, and again only when the firmware changes. The orchestrator then sets mode, TLS and the stimulus before every run with `field/node-config.sh` and checks the heartbeats; a node that does not report the published `cfg`, `arch` and `tls` makes the run `invalid`. `--config-channel flash` keeps the old path with the fixed builds and a reflash prompt whenever mode or TLS changes.
- On Monitoring: create the orchestrator SSH key, install it on the hub with `prepare-hub.sh --ssh-pubkey-file` and on Cloud. Keep the password of the hub `monitor` user in `~/.agri-exp/hub-monitor.pass`. The hub holds no SSH key for Cloud or Monitoring.
- Check the time: `chronyc sources` on the hub must show 10.20.0.10, which needs the tunnel up first.
- `prepare-hub.sh --orchestrator-user <user>` writes `/etc/sudoers.d/agri-field`: `sudo -n` without a password for `field/fault.sh`, `field/wan-counter.sh` and `field/cpu-governor.sh` of this checkout only, checked with `visudo -c`. No `pkill`: a fault that does not end is stopped with `fault.sh stop`.

## Limits

- Results exist only per pump action. Real soil moves slowly, so the runs use the stimulus: a 140 s square wave on the value fed to the rule, 6 full cycles in the 900 s F1 window, with the probe still recorded. In F2 the fault starts 15 s into a dry half, so the pump is open when it begins. A run without results stays `ok` with a warning.
- `.link_lost` is expected only for the hub fault in `fog` and `cloud`. In `edge` the pump stays on the node by design, and the WAN and N2 faults leave the link to the hub up; analysis marks these cells `n/a`, not missing. `detection_s` is expected in every run.
- Real nftables, hostapd, RouterOS, WireGuard, Mosquitto per-listener settings and Docker were not exercised by the unit tests. The DOCKER-USER rules and the route rule run in network namespaces in CI (`infra/tests/netns-firewall.sh`), with iptables chains that copy the order of Docker and ufw, not with Docker itself.
- Link outages in the analysis run from `link_lost.ts` (node clock) to the next broker arrival `rx_ts` of that node (hub clock). Both clocks follow the hub chrony, so the error is small. An outage starts when the node noticed the loss, not when the link failed.
- The Wi-Fi bytes of a one-NIC hub come from nftables counters on the node addresses, both directions. They count the IP layer only: no 802.11 or Ethernet headers, no ARP, no management frames, so they are lower than the interface counters of the hostapd hub. `meta.json` `wifi_bytes_source` says which (`nft` or `iface`).
- Latency is `t_actuator - t_sensor`, both from the N1 clock, so it does not depend on the clock of the hub or Cloud. `t_decision` is on the clock of the deciding machine.
