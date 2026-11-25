# Physical field system

Two ESP32 nodes (edge), one hub laptop near the field (fog) and the Cloud VM (cloud). It serves RQ2 (component failures) and RQ3 (node energy, security, TLS cost). Physical latencies are never merged with virtual results.

## Hub

Ubuntu 24.04 amd64 laptop running the same images as Fog (`infra/compose/hub`).

| Item | Value |
|---|---|
| Access point | `agri-field`, WPA2, 2.4 GHz, fixed channel, country TR |
| Field network | 192.168.50.0/24: hub .1, N1 .10, N2 .11 as fixed leases |
| Internet from field | None, no NAT |
| Uplink | Ethernet |
| Time | chrony client of Monitoring over the tunnel, and server for the nodes, `allow 192.168.50.0/24`. `local stratum 10 orphan` keeps serving the nodes when the tunnel is down |
| Broker | `192.168.50.1:1883` user and password, `192.168.50.1:8883` TLS, `10.30.0.2:1883` monitor listener |
| Firewall | 1883, 8883, 123 only from the field network; SSH from the uplink, and from Monitoring on `wg0`; monitoring ports only from Monitoring on `wg0` |
| Power | Sleep and lid-close actions disabled |

Only the hub connects to the cloud (NSX DNAT 8883, TLS).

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
sudo field/prepare-hub.sh --wifi-if <wifi> --uplink-if <uplink> --psk-file <file> --n1-mac <mac> --n2-mac <mac> --ssh-pubkey-file <key> --orchestrator-user <user>
cp infra/compose/hub/.env.example infra/compose/hub/.env
```

Fill the passwords and `UPSTREAM_MQTT_HOST` with the public NSX address, not 10.20.0.11. The uplink must leave the tunnel out of the MQTT path, and `wan-counter.sh` counts this address.

### Before a campaign

- Flash `field` on N1 and `climate` on N2 once, and again only when the firmware changes. The orchestrator then sets mode, TLS and the stimulus before every run with `field/node-config.sh` and checks the heartbeats; a node that does not report the published `cfg`, `arch` and `tls` makes the run `invalid`. `--config-channel flash` keeps the old path with the fixed builds and a reflash prompt whenever mode or TLS changes.
- On Monitoring: create the orchestrator SSH key, install it on the hub with `prepare-hub.sh --ssh-pubkey-file` and on Cloud. Keep the password of the hub `monitor` user in `~/.agri-exp/hub-monitor.pass`. The hub holds no SSH key for Cloud or Monitoring.
- Check the time: `chronyc sources` on the hub must show 10.20.0.10, which needs the tunnel up first.
- Allow `sudo -n` for `field/fault.sh`, `field/wan-counter.sh` and `pkill` for that user on the hub.

## Limits

- Results exist only per pump action. Real soil moves slowly, so the runs use the stimulus: a 140 s square wave on the value fed to the rule, 6 full cycles in the 900 s F1 window, with the probe still recorded. In F2 the fault starts 15 s into a dry half, so the pump is open when it begins. A run without results stays `ok` with a warning.
- `.link_lost` is expected only for the hub fault in `fog` and `cloud`. In `edge` the pump stays on the node by design, and the WAN and N2 faults leave the link to the hub up; analysis marks these cells `n/a`, not missing. `detection_s` is expected in every run.
- Real nftables, hostapd, WireGuard, Mosquitto per-listener settings and Docker were not exercised by the tests.
- Latency is `t_actuator - t_sensor`, both from the N1 clock, so it does not depend on the clock of the hub or Cloud. `t_decision` is on the clock of the deciding machine.
