# Field runbook

The order of work for the physical system on a lab desk: the desktop hub, the MikroTik access point, N1 and N2 on the bench, the pump discharging into a return bucket. `docs/field-system.md` describes the system, `field/README.md` the hub scripts, `field/mikrotik/README.md` the access point, `firmware/README.md` the nodes.

## Roles of the machines

| Machine | Does | Does not |
|---|---|---|
| Desktop hub | Ubuntu Server 24.04 on its own WD Purple HDD, one Ethernet port. Hub stack, `fault.sh`, `wan-counter.sh`, `hub-power.py` | Wi-Fi: it has no Wi-Fi card. Open connections to Monitoring or the access VM; `forward-hub.sh` drops them, except UDP 123 |
| MikroTik hAP lite RB941-2nD | Field Wi-Fi (RouterOS 7, `wireless` package), DHCP, gateway 192.168.50.254, NAT to the home modem on ether1 | Let N1 and N2 reach the internet: only the hub (.1) is forwarded to ether1 |
| HP Victus laptop | The extra hub energy experiment only: Ubuntu Server from a USB stick, Ethernet to the MikroTik LAN, the same hub identity | Run at the same time as the desktop. Touch its internal SSD (SMART 301) |
| Monitoring VM | Field orchestrator, panel, Prometheus | Run anything on the nodes |
| Operator device | Its own WireGuard peer and an SSH session to Monitoring | Carry experiment traffic |
| Admin machine | CA key, certificates, broker users, `pio` builds and uploads | Stay in the tunnel during a run |

The hub cannot be the operator console: it cannot open SSH to Monitoring, and its screen is not where the orchestrator asks its questions.

## Field network

| Address | Holder |
|---|---|
| 192.168.50.0/24 | Field LAN on the MikroTik bridge (ether2 to ether4 and wlan1) |
| 192.168.50.254 | MikroTik, gateway and DHCP server |
| 192.168.50.1 | Hub, static by netplan, no DHCP |
| 192.168.50.10, .11 | N1, N2, static DHCP leases by MAC, outside the pool |
| 192.168.50.100 to .150 | DHCP pool |

Wi-Fi: 2.4 GHz, 20 MHz, fixed channel, WPA2-AES, WPS off. ether1 is the WAN port to the home modem (double NAT). The hub reaches the internet and the WireGuard endpoint through the MikroTik.

`experiments/env-field.yml` is the single source of the node addresses: `node_macs` and `node_ips`. `field/mikrotik/render_rsc.py` writes the static leases of the `.rsc` from it, the orchestrator passes the addresses to `wan-counter.sh` and `fault.sh --verify`, and the start of every campaign compares them with the leases on the MikroTik and with the inventory; a difference stops the campaign. The reservations may stay outside the DHCP pool, and they must: the inventory check refuses an address inside .100 to .150.

## Operator console

1. On the operator device: `infra/access/gen-client-key.sh operator`. Keep the private key there.
2. On the access VM: `sudo infra/access/add-peer.sh operator <public key> 10.30.0.20`. Use an address that is not 10.30.0.1 or 10.30.0.2.
3. Fill `infra/access/client.conf.example` on the operator device: `Address = 10.30.0.20/32`, the server key, `Endpoint = <public NSX address>:51820`.
4. `ssh <user>@10.20.0.10`, then `tmux new -s field`. Start every campaign inside this tmux session; `tmux attach -t field` comes back to it.
5. Keep a second tmux window on the hub for logs: `ssh <user>@10.30.0.2` from Monitoring, `docker logs -f agri-hub-mosquitto-1`.

## Hardware notes

| Item | Rule |
|---|---|
| DS18B20 | 4.7 kΩ pull-up from DATA (GPIO4) to **3.3 V**, never 5 V. The ESP32 inputs are not 5 V tolerant |
| YF-S401 | Supply 5 V. The pulse output reaches 5 V, so it goes to GPIO27 through a divider: 10 kΩ from the sensor to GPIO27, 20 kΩ from GPIO27 to GND, about 3.3 V at the pin. Common ground with the ESP32 |
| Pump driver | D4184 MOSFET module: SIG from GPIO26, GND shared, pump on the module output, flyback diode across the pump. The pump runs from its own supply, not from the ESP32 5 V pin |
| INA219 | High side of the N1 supply, I2C on GPIO21/22, address 0x40. Optional on N2 with the same wiring |
| USB after flashing | **Unplug USB from the node after every upload.** USB feeds the ESP32 past the INA219, so a plugged cable makes the energy figures wrong |
| Water | The pump draws from a supply bucket and discharges into the return bucket. Check the hose ends before each campaign; a dry pump gives `.no_flow` closes |
| Hub disk | The desktop runs from its WD Purple HDD. Check it with `sudo smartctl -H /dev/sdX` before a campaign |

## Setup order

Once, before the first campaign. Each step ends with a check; stop at the first one that fails.

| # | Step | Where | Check |
|---|---|---|---|
| 1 | Install Ubuntu Server 24.04 on the WD Purple HDD, Ethernet to a MikroTik LAN port, temporary DHCP during the installation | Desktop | `ip -4 addr` shows an address |
| 2 | MikroTik: `field/mikrotik/README.md`, steps 1 to 6: reset, `.rsc` from `render_rsc.py`, the `agri-hub` user with the hub key | Admin, MikroTik | `/ip dhcp-server lease print` shows N1 and N2 static, `/user print` shows `agri-hub` in `agri-hub-ro` |
| 3 | Hub certificate `broker/gen-server-cert.sh hub --san hub.agri-field --san 192.168.50.1`, Cloud certificate with the public NSX address | Admin | Files under `broker/hub/secrets/certs/` copied to the hub |
| 4 | Hub broker users from `broker/README.md`, password of `hub` in `FIELD_STATUS_MQTT_PASSWORD` | Admin, hub | `secrets/passwd`, `passwd-monitor`, `acl`, `acl-monitor` all exist |
| 5 | WireGuard keys and peer 10.30.0.2, `wg0.conf` with an IP `Endpoint` and `PersistentKeepalive = 25` (double NAT) | Hub, access VM | `sudo wg show` has a recent handshake |
| 6 | `forward-hub.sh --mgmt-if ens160` | Access VM | Eight `route allow` rules to 10.30.0.2 |
| 7 | Monitoring static route | Monitoring | `ip route get 10.30.0.2` shows `via 10.20.0.5` |
| 8 | `sudo field/prepare-hub.sh --field-ap mikrotik --field-if <ethernet> --ssh-pubkey-file <key> --orchestrator-user <user> --campaign-mode on`, first with `--dry-run`, then with `--apply-network` at the console | Hub | All eleven steps without error; `sudo -l -U <user>` lists the three field scripts; `ip -4 addr` shows 192.168.50.1/24, `ip route` the default via .254, `cat /proc/sys/net/ipv6/conf/<ethernet>/disable_ipv6` is 1 |
| 9 | `sudo bash field/check-firewall.sh hub --field-if <ethernet>`, then `probe --expect lan` on a laptop in the LAN and `probe --expect outside` on Monitoring | Hub, LAN, Monitoring | `check-firewall: all passed` three times |
| 10 | `include/secrets.h` with `WIFI_SSID`, `WIFI_PASSWORD`, `MQTT_PASSWORD`, `MQTT_CA_PEM`; flash `field` on N1 and `climate` on N2 | Admin | Serial: `wifi ps none`, then `broker link up` |
| 11 | Calibration: `firmware/include/calibration.h`, raw values in dry soil and water, flash `field` on N1 again | Admin | Soil percentages near 0 in dry soil and near 100 in water |
| 12 | `infra/compose/hub/.env` from the example, `UPSTREAM_MQTT_HOST` the public NSX address | Hub | `field/switch-mode.sh fog --dry-run` shows no missing variable |
| 13 | `/etc/agri/mikrotik.conf` from `field/mikrotik/mikrotik.conf.example`, then `bash field/ap-mikrotik.sh ready` and `stations` as the orchestrator user | Hub | `wlan_running=true`; two `mac-address=` lines |
| 14 | Orchestrator on Monitoring: `env-field.yml` from `env-field-mikrotik.example.yml` with `field_if`, `node_macs`, `node_ips`, `weak_method: physical`; SSH key on hub and Cloud; `~/.agri-exp/hub-monitor.pass`; `sudo -n` on the hub for `fault.sh`, `wan-counter.sh`, `cpu-governor.sh` from step 8 (`/etc/sudoers.d/agri-field`) | Monitoring | `python run.py matrices/field-f1.yml --dry-run` prints 27 runs and the `ap-mikrotik.sh` commands |
| 15 | Soak test: `bash field/soak.sh --hours 9 --mqtt-password-file <file with the password of the hub broker user monitor>` overnight with both nodes on | Hub | `report.md` starts with `PASS` |

`prepare-hub.sh` with `--campaign-mode on` stops unattended upgrades and automatic reboots for the campaign. Turn it off afterwards with `--campaign-mode off`.

## First pilot checklist

Things the tests do not prove. Do them once on the real hardware before the first counted run.

| Item | Command | Pass |
|---|---|---|
| Mosquitto `per_listener_settings` | `docker logs <hub mosquitto container> 2>&1 \| head` | Three listeners open, 1883, 1884, 8883, no "Error" line |
| Field listener refuses `monitor` | `mosquitto_sub -h 192.168.50.1 -u monitor -P <pass> -t '#' -C 1 -W 5` | Connection refused, not authorised |
| TLS handshake with the node name | From a laptop in the LAN: `openssl s_client -connect 192.168.50.1:8883 -servername hub.agri-field -CAfile ca.crt -verify_hostname hub.agri-field </dev/null` | `Verify return code: 0 (ok)` |
| Node TLS | `field/node-config.sh n1 --arch fog --tls on`, watch the serial port; then `--tls off` | The node restarts, connects on 8883, then on 1883 |
| Power save | Serial port of each node after a Wi-Fi drop: unplug the MikroTik for 10 s | `wifi ps none` after every join; the first heartbeat has `"wifi_ps":"none"` |
| Nodes have no internet | On the MikroTik: `/ip firewall filter print stats` while N1 runs | `agri-nodes-no-internet` counts packets only when a node tries an outside address; `agri-hub-out` counts the hub |
| WireGuard | `sudo wg show`, `chronyc sources` | Handshake under 2 min, 10.20.0.10 selected with `*` |
| WAN fault | `sudo field/fault.sh wan 30s --block-all --verify --node n1=192.168.50.10 --node n2=192.168.50.11` during a fog run | `verify moment=down cloud_tcp=blocked nodes=n1,n2 wg=up`, `verify moment=mid cloud_tcp=blocked nodes=n1,n2 wg=up`, `verify moment=up cloud_tcp=open nodes=n1,n2 wg=up`; SSH and the tunnel stay up |
| WAN counter | `sudo field/wan-counter.sh start pilot --node n1=192.168.50.10 --node n2=192.168.50.11` and `stop pilot` in cloud mode | `cloud_tx_bytes`, `mgmt_bytes`, `node_tx_bytes` and `node_rx_bytes` above 0 |
| Hub power | `python3 field/hub-power.py sources` as the orchestrator user | Desktop: `"sources": ["rapl"]`; laptop: `["battery", "rapl"]` |

## Weak Wi-Fi: the physical method

F1 has 9 weak Wi-Fi runs, `f1_weak`, TLS off. The campaign uses `weak_method: physical`:

- The weak runs come after the 18 normal runs as one block of 9 and need the operator: one prompt to move N1 to the marked weak position before the block, one to move it back after it.
- Lowering the MikroTik power would weaken only the AP to node direction, and lowering the ESP32 power would change the energy that F1 measures. `weak_method: txpower` stays as the fallback: on the MikroTik it sets `tx-power-mode=all-rates-fixed tx-power=<dBm>` and puts `default` back at the end of a run, after an error and on Ctrl-C. It needs the `agri-hub-rw` group on the MikroTik. With `field_ap: external` it is refused before any run.

Choose and mark the position once, in the pilot:

1. Run one normal and one weak run into a separate data folder: `python run.py matrices/field-f1.yml --data data-pilot --yes --only f1-fog-tls0-k00 f1_weak-fog-tls0-wweak-k00`
2. Compare the two `meta.json` files under `wifi_link`: downlink `window.n1.rssi_dbm` (the node heartbeat) and uplink `stations.start.n1.signal_dbm` and `stations.end.n1.signal_dbm` (the MikroTik registration table, `source: mikrotik`).
3. Move N1, or add an attenuator, until both directions are at least 6 dB lower in the weak run. Mark the position: tape on the desk, distance in cm, a photo, the attenuator value. Set `weak_rssi_dbm` around the measured N1 downlink.

The analysis repeats the check for every weak run against the median of the normal runs of its architecture: `weakened` is `true` when every direction it can use is 6 dB or more lower, `false` when one is not, and `unknown` when the start or end station sample is missing, for example because the MikroTik did not answer. `field_f1_weak_check` lists the weak runs with the unknown ones first. With `field_ap: external` the uplink is not measured, `wifi_link.uplink_measured` is `false` and the check uses the downlink only.

## Campaign order

Use `--dry-run` first; it prints the plan, the duration and the operator prompts.

```
python run.py matrices/field-f1.yml --dry-run --detail all
python run.py matrices/field-f1.yml --yes --limit 18
python run.py matrices/field-f1.yml --yes
python run.py matrices/field-f2.yml --yes --operator-last --limit 27
python run.py matrices/field-f2.yml --yes --operator-last
```

| Day | Command | Runs | Estimated | Operator |
|---|---|---|---|---|
| 1 | F1 with `--limit 18` | 18 normal runs | 7 h 18 min | No |
| 2 | F1 again | the 9 weak runs as one block | 3 h 39 min | At the desk: a prompt at the start and the end of the block |
| 3 | F2 with `--limit 27` | 27, wan and hub | 9 h 27 min | No |
| 4 | F2 again | the 9 N2 power runs | 2 h 45 min | At the desk |

The desktop records its package energy (RAPL) during every run. Before the campaign, and again after it, measure the idle hub with the containers stopped:

```
python run.py hub-idle --minutes 10
```

The hub fault of F2 stops the hub stack only. The MikroTik stays up, so the nodes keep Wi-Fi and lose only the broker, as with the hostapd setup before.

## Laptop experiment (hub energy on battery)

The laptop takes the place of the desktop for one matrix, `matrices/field-laptop-energy.yml`: three architectures × 3, TLS off, normal Wi-Fi, `hub_label: laptop`. The hub energy comes from its battery.

1. Shut the desktop down. **The two machines are never on at the same time**: they share 192.168.50.1, 10.30.0.2 and the hub certificate.
2. Boot the laptop from the Ubuntu Server USB stick, never from its internal SSD. Ethernet to a MikroTik LAN port.
3. Move the hub identity, see below, then `sudo field/prepare-hub.sh --field-ap mikrotik --field-if <ethernet> --orchestrator-user <user> --campaign-mode on --apply-network` at the console.
4. Checks: `sudo wg show` has a handshake under 2 min; `openssl s_client -connect 192.168.50.1:8883 -servername hub.agri-field -CAfile ca.crt </dev/null` gives `Verify return code: 0 (ok)` from a LAN laptop; both nodes reconnect (`bash field/ap-mikrotik.sh stations` lists both, and the panel shows their heartbeats).
5. Idle reference on battery: unplug the charger, `python run.py hub-idle --minutes 10 --hub-label laptop`.
6. Runs in battery blocks: `python run.py matrices/field-laptop-energy.yml --yes --hub-label laptop --block-size 3`. A block is one repetition: one edge, one fog and one cloud run in the random order of that repetition, so every block is balanced. `--block-size` must be a multiple of 3 and must split the repetitions into whole blocks, otherwise the command stops with an error. `meta.json` records `block_index`. Add `--idle-per-block` for a 5 min hub idle with the containers stopped at the start of each block (off by default). It runs after the battery gate, so never on the charger; its `idle.json` carries the same `block_index`, and an idle in which the battery was not `Discharging` throughout is written with `valid: false` and its reason and left out of the analysis. Each block stops after its runs and asks for a charge. Charge the battery, unplug the charger, run the same command again. A run starts only when the battery is `Discharging` and at or above `battery_min_pct` (40 by default); otherwise the panel shows "operator waiting" and the orchestrator asks again after Enter.
7. Back to the desktop: shut the laptop down, boot the desktop, run the checks of step 4.

The data goes to `data/field-laptop-energy/laptop/`. The analysis never mixes these runs into the main campaign: they get their own `field_f1_laptop` tables, and `field_hub_power` reports the hub power by `hub_label` and architecture, also with the idle power subtracted. `field_hub_power_blocks` shows the block effect: per block the battery % at its start and end, the block idle and the mean power of each architecture.

### Moving the hub identity

| Item | From | To | How |
|---|---|---|---|
| WireGuard private key and config | `/etc/wireguard/wg0.conf` | same path | In the archive; mode 600; `sudo systemctl enable --now wg-quick@wg0` |
| Hub certificate | `broker/hub/secrets/certs/server.crt`, `server.key`, `ca.crt` | same path in the hub checkout | In the archive; `server.key` mode 640 |
| Broker users | `broker/hub/secrets/passwd`, `passwd-monitor`, `acl`, `acl-monitor` | same path | In the archive |
| Hub settings | `infra/compose/hub/.env`, `/etc/agri/mikrotik.conf`, the MikroTik SSH key and `known_hosts_mikrotik` | same paths | In the archive; the MikroTik user is bound to 192.168.50.1, so it works from either machine |
| Orchestrator SSH key | `~/.ssh/authorized_keys` of the orchestrator user | same | `prepare-hub.sh --ssh-pubkey-file` |

The files travel as one encrypted archive, never as loose files on the stick. On the desktop, with the user name and checkout path of the hub:

```
sudo tar -C / -cpf - etc/wireguard/wg0.conf etc/agri/mikrotik.conf \
  home/<user>/agri-iot-v2/broker/hub/secrets home/<user>/agri-iot-v2/infra/compose/hub/.env \
  home/<user>/.ssh/agri_mikrotik_ed25519 home/<user>/.ssh/known_hosts_mikrotik \
  | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -out /media/<usb>/hub-identity.tar.enc
```

`openssl` asks for the password twice; type it, it is never written to a file or given on the command line. On the laptop, after cloning the same checkout path:

```
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -in /media/<usb>/hub-identity.tar.enc | sudo tar -C / -xpf -
sudo chmod 600 /etc/wireguard/wg0.conf
chmod 640 ~/agri-iot-v2/broker/hub/secrets/certs/server.key
shred -u /media/<usb>/hub-identity.tar.enc
```

`shred` is not reliable on flash memory, so format the stick afterwards as well (`sudo wipefs -a /dev/<usb device>`, then a new file system). **The CA private key never goes to the hub, a VM or the repository.** Only `ca.crt` travels. The SSH host key of the laptop differs from the desktop: on Monitoring, `ssh-keygen -R 10.30.0.2` before the first connection, and again after going back.

## N2 power cut in F2

Runs with `fault: node` ask the operator twice.

1. "Cut the power of N2 and press Enter at the same moment." Pull the N2 supply plug, not the USB cable, and press Enter with the other hand.
2. After the fault time `fault.sh` records `up`, and the orchestrator asks to restore the power. Plug N2 back in and press Enter.

N2 must be powered again well before the 300 s recovery window ends, so that it rejoins the network and the broker inside the run.

## After a run

- `python run.py <matrix> --list` prints the plan in run order. A new start skips finished runs; `--retry-failed` repeats failed, incomplete and invalid runs.
- Before leaving the desk: pump supply off, nodes unplugged, `sudo nft list tables` on the hub shows no `agri_fault` table, `bash field/ap-mikrotik.sh txpower-get` shows `tx_power_mode=default`.
- After the campaign: `sudo field/prepare-hub.sh --field-ap mikrotik --field-if <ethernet> --campaign-mode off`.

## hostapd fallback

The hub used to be its own access point with hostapd and dnsmasq. `field_ap: hostapd` (the default of `env-field.yml`) keeps that path and its dry runs unchanged. It is kept only as a fallback, for a TP-Link Archer T3U Plus USB adapter on a hub with a free USB port: `prepare-hub.sh --wifi-if <wifi> --uplink-if <ethernet>` and `field/README.md`, section "hostapd fallback". Its SSID is `FIELD_SSID` in `infra/compose/hub/.env`, with no default, and must equal `WIFI_SSID` in `firmware/include/secrets.h`.
