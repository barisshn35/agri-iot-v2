# Field runbook

The order of work for the physical system on a lab desk: hub laptop, N1 and N2 on the bench, pump discharging into a return bucket. `docs/field-system.md` describes the system, `field/README.md` the hub scripts, `firmware/README.md` the nodes. The hub uplink is Ethernet. There is no USB tethering and no 4G path.

## Roles of the machines

| Machine | Does | Does not |
|---|---|---|
| Hub laptop | Access point, hub stack, `fault.sh`, `wan-counter.sh` | Open connections to Monitoring or the access VM. `forward-hub.sh` drops them, except UDP 123 |
| Monitoring VM | Field orchestrator, panel, Prometheus | Run anything on the nodes |
| Operator device | Second laptop with its own WireGuard peer and an SSH session to Monitoring | Carry experiment traffic |
| Admin machine | CA key, certificates, broker users, `pio` builds and uploads | Stay in the tunnel during a run |

The hub laptop cannot be the operator console: it cannot open SSH to Monitoring, and its screen is not where the orchestrator asks its questions.

## Operator console

1. On the operator device: `infra/access/gen-client-key.sh operator`. Keep the private key there.
2. On the access VM: `sudo infra/access/add-peer.sh operator <public key> 10.30.0.20`. Use an address that is not 10.30.0.1 or 10.30.0.2.
3. Fill `infra/access/client.conf.example` on the operator device: `Address = 10.30.0.20/32`, the server key, `Endpoint = <public NSX address>:51820`.
4. `ssh <user>@10.20.0.10`, then `tmux new -s field`. Start every campaign inside this tmux session. A dropped Wi-Fi or a closed lid on the operator device then leaves the run alone; `tmux attach -t field` comes back to it.
5. Keep a second tmux window on the hub for logs: `ssh <user>@10.30.0.2` from Monitoring, `journalctl -fu hostapd -u dnsmasq`.

## Hardware notes

| Item | Rule |
|---|---|
| DS18B20 | 4.7 kΩ pull-up from DATA (GPIO4) to **3.3 V**, never 5 V. The ESP32 inputs are not 5 V tolerant |
| YF-S401 | Supply 5 V. The pulse output reaches 5 V, so it goes to GPIO27 through a divider: 10 kΩ from the sensor to GPIO27, 20 kΩ from GPIO27 to GND, about 3.3 V at the pin. Common ground with the ESP32 |
| Pump driver | D4184 MOSFET module: SIG from GPIO26, GND shared, pump on the module output, flyback diode across the pump. The pump runs from its own supply, not from the ESP32 5 V pin |
| INA219 | High side of the N1 supply, I2C on GPIO21/22, address 0x40. Optional on N2 with the same wiring; the firmware tries it on both roles and stays silent when it is absent |
| USB after flashing | **Unplug USB from the node after every upload.** USB feeds the ESP32 past the INA219, so a plugged cable makes the energy figures wrong. Power the node only through the INA219 path during a run |
| Water | The pump draws from a supply bucket and discharges into the return bucket. Check the hose ends before each campaign; a dry pump gives `.no_flow` closes |

## Wi-Fi card checks (Intel AX211)

Run these on the hub before `prepare-hub.sh`:

```
iw list | sed -n '/Supported interface modes/,/Band 1/p'
iw reg get
iw phy phy0 channels | sed -n '/Band 1/,/Band 2/p'
```

| Check | Expected | When not |
|---|---|---|
| Interface modes | `* AP` is listed | The card cannot serve the field network; use a USB adapter with AP support |
| Regulatory domain | `country TR` or a self-managed phy that lists TR | Run `sudo iw reg set TR`, then check again |
| Channels 1, 6, 11 | Listed at 2412, 2437, 2462 MHz without `No IR` and without `disabled` | Intel firmware marks channels `No IR` until it sees another access point. Choose a channel without the flag with `--channel`; if all three carry it, hostapd fails with "Could not set channel", use a USB adapter |

The default channel is 6. hostapd runs 802.11n with an empty `ht_capab`, so 20 MHz only, and `ieee80211w=0`, because the ESP32 Arduino core joins WPA2 networks with management frame protection off.

## Netplan and the Wi-Fi interface

`prepare-hub.sh` stops when a file under `/etc/netplan` names the Wi-Fi interface under `wifis:`. netplan would start `wpa_supplicant` on it and take the interface from hostapd. Remove that block, keep the Ethernet uplink under `ethernets:`, run `sudo netplan apply`, then run `prepare-hub.sh` again.

## Setup order

Once, before the first campaign. Each step ends with a check; stop at the first one that fails.

| # | Step | Where | Check |
|---|---|---|---|
| 1 | Ethernet uplink up with DHCP or a static address, Wi-Fi interface not in netplan | Hub | `ip route` shows the default route on the Ethernet interface |
| 2 | Wi-Fi card checks above | Hub | AP mode, TR, a channel without `No IR` |
| 3 | Hub certificate `broker/gen-server-cert.sh hub --san hub.agri-field --san 192.168.50.1`, Cloud certificate with the public NSX address | Admin | Files under `broker/hub/secrets/certs/` copied to the hub |
| 4 | Hub broker users from `broker/README.md`, password of `hub` in `FIELD_STATUS_MQTT_PASSWORD` | Admin, hub | `secrets/passwd`, `passwd-monitor`, `acl`, `acl-monitor` all exist |
| 5 | WireGuard keys and peer 10.30.0.2, `wg0.conf` with an IP `Endpoint` | Hub, access VM | `sudo wg show` has a recent handshake |
| 6 | `forward-hub.sh --mgmt-if ens160` | Access VM | Eight `route allow` rules to 10.30.0.2 |
| 7 | Monitoring static route | Monitoring | `ip route get 10.30.0.2` shows `via 10.20.0.5` |
| 8 | `sudo field/prepare-hub.sh --wifi-if <wifi> --uplink-if <ethernet> --psk-file <file> --ssh-pubkey-file <key> --orchestrator-user <ssh user of the orchestrator>`, first with `--dry-run` | Hub | Ends with all eleven steps, no error; `/etc/sudoers.d/agri-field-iw` allows only `iw dev <wifi> set txpower fixed *`, `set txpower auto` and `station dump` |
| 9 | Flash both nodes once with the run-time images, `pio run -e field` on N1 and `pio run -e climate` on N2, the CA filled in `secrets.h`. Read the MAC lines on the serial port, run `prepare-hub.sh` again with `--n1-mac` and `--n2-mac` | Admin, hub | `/etc/dnsmasq.d/agri-field.conf` has both `dhcp-host` lines |
| 10 | Calibration: copy `firmware/include/calibration.h.example` to `calibration.h`, read the `raw soil10=… soil30=…` lines with the probes in dry soil and in water, enter the values, flash `field` on N1 again | Admin | Soil percentages near 0 in dry soil and near 100 in water |
| 11 | `infra/compose/hub/.env` from the example, `UPSTREAM_MQTT_HOST` the public NSX address | Hub | `field/switch-mode.sh fog --dry-run` shows no missing variable |
| 12 | Orchestrator on Monitoring: `env-field.yml` with `weak_method`, SSH key on hub and Cloud, `~/.agri-exp/hub-monitor.pass`, `sudo -n` on the hub for `fault.sh`, `wan-counter.sh`, `pkill`; the `iw` rule comes from step 8 | Monitoring | `python run.py matrices/field-f1.yml --dry-run` prints 27 runs; as the orchestrator user on the hub, `sudo -n iw dev <wifi> station dump` lists both nodes |

## First pilot checklist

Things the tests do not prove. Do them once on the real hardware, in this order, before the first counted run.

| Item | Command | Pass |
|---|---|---|
| Mosquitto `per_listener_settings` | `docker logs <hub mosquitto container> 2>&1 \| head` | Three listeners open, 1883, 1884, 8883, no "Error" line |
| Field listener refuses `monitor` | `mosquitto_sub -h 192.168.50.1 -u monitor -P <pass> -t '#' -C 1 -W 5` | Connection refused, not authorised |
| Monitor listener refuses others | From Monitoring: `mosquitto_sub -h 10.30.0.2 -p 1883 -u orchestrator -P <pass> -t '#' -W 5` | Connection refused |
| TLS handshake with the node name | From a laptop on `agri-field`: `openssl s_client -connect 192.168.50.1:8883 -servername hub.agri-field -CAfile ca.crt -verify_hostname hub.agri-field </dev/null` | `Verify return code: 0 (ok)` |
| Node TLS | `field/node-config.sh n1 --arch fog --tls on`, watch the serial port; then `--tls off` | The node restarts, connects on 8883, then on 1883; the heartbeat carries the new `cfg` and `tls` |
| Stored configuration | Power N1 off and on with the hub stack stopped | The boot line shows the last `cfg`, not `build` |
| hostapd | `systemctl status hostapd`, `iw dev <wifi> info` | Active, `type AP`, the chosen channel, `width: 20 MHz` |
| Transmit power | `sudo -n iw dev <wifi> set txpower fixed 500; echo $?; iw dev <wifi> info`, then `sudo -n iw dev <wifi> set txpower auto; iw dev <wifi> info` | Exit 0, `txpower 5.00 dBm`, then the old value again. A non-zero exit or another value means the card or driver ignores the setting: use `weak_method: physical` |
| Leases | `cat /var/lib/misc/dnsmasq.leases` after both nodes join | N1 .10, N2 .11 |
| No route out of the field network | From a laptop on `agri-field`: `ping -c 3 1.1.1.1` and `ping -c 3 <Ethernet gateway>` | Both fail |
| WireGuard | `sudo wg show`, `chronyc sources` | Handshake under 2 min, 10.20.0.10 selected with `*` |
| nftables | `sudo field/fault.sh wan 30s` during a fog run, then `sudo nft list tables` | `agri_fault` present during the fault and gone after, the tunnel and SSH stay up |
| WAN counter | `sudo field/wan-counter.sh start pilot` and `stop pilot` in cloud mode | `cloud_tx_bytes` above 0, `mgmt_bytes` above 0 |

## Weak Wi-Fi: choosing the method in the pilot

F1 has 9 weak Wi-Fi runs, `f1_weak`, TLS off. `env-field.yml` picks how the signal is weakened:

- `weak_method: txpower`, the default. The orchestrator lowers the transmit power of the hub to `weak_txpower_mbm` (500 mBm, 5 dBm) before the capture and puts it back on `auto` at teardown, also after an error or Ctrl-C. The weak runs sit between the normal runs. No operator.
- `weak_method: physical`. The hub power stays as it is. The weak runs come after all normal runs as one block: one prompt to move N1 to the weak position before the block, one to move it back after it.

A lower hub power weakens only the hub to node direction. The node heartbeat `wifi_rssi` measures that direction (downlink). `iw station dump` on the hub measures the other one (uplink, node to hub), and the orchestrator reads it at the start and end of every F1 window. Choose the method once, before the campaign:

1. Set `weak_method: txpower`. Run one normal and one weak run into a separate data folder, so that the campaign state stays clean:
   `python run.py matrices/field-f1.yml --data data-pilot --yes --only f1-fog-tls0-k00 f1_weak-fog-tls0-wweak-k00`
2. If the weak run ends `invalid` with `wifi_txpower`, the driver refused or ignored the power. Go to step 4.
3. Compare the two `meta.json` files under `wifi_link`: downlink `window.n1.rssi_dbm`, uplink `stations.start.n1.signal_avg_dbm` and `stations.end.n1.signal_avg_dbm`. If both directions are at least 6 dB lower in the weak run, keep `txpower` and set `weak_rssi_dbm` around the measured N1 downlink. If the downlink fell and the uplink did not, go to step 4.
4. Set `weak_method: physical`. Find a position for N1, or an attenuator on its antenna, that lowers both directions by at least 6 dB. Mark it so that it can be repeated: tape on the desk, distance in cm, a photo, the attenuator value. Write it in the lab notebook. Run the weak pilot run again and check both directions as in step 3; set `weak_rssi_dbm` from it.
5. Keep the method for the whole campaign. Each `meta.json` records `wifi_link.method` and `wifi_link.block`; the analysis notes a block, because the weak block then also differs from the normal runs in time.

`rssi_out_of_band` in the warnings means the N1 mean RSSI at the end of the warmup was outside `weak_rssi_dbm`; the run still counts. The analysis adds `rssi_not_lowered` for a weak run that is less than 6 dB below the normal median of its architecture, once per direction.

## Campaign order

F1 and F2 run on the lab desk only. Use `--dry-run` first; it prints the plan, the duration and the operator prompts.

```
python run.py matrices/field-f1.yml --dry-run --detail all
python run.py matrices/field-f1.yml --yes
python run.py matrices/field-f2.yml --yes --operator-last --limit 27
python run.py matrices/field-f2.yml --yes --operator-last
```

The orchestrator sets mode, TLS and the stimulus on the nodes before every run, so there is no reflash prompt. `--yes` skips the question before the start. The only prompts left are the two in every N2 power run, 18 in F2, and with `weak_method: physical` the two around the weak block of F1. `--operator-last` puts the 9 N2 power runs after the others:

| Day | Command | Runs | Estimated | Operator |
|---|---|---|---|---|
| 1 | F1 | 27, 9 of them weak Wi-Fi | 10 h 57 min | No with `txpower`, all of F1 unattended |
| 2 | F2 with `--limit 27` | 27, wan and hub | 9 h 27 min | No |
| 3 | F2 again | the 9 N2 power runs | 2 h 45 min | At the desk |

With `weak_method: physical` the weak block starts after the 18 normal runs, about 7 h 18 min after the start. Run day 1 as `--limit 18` unattended, then F1 again at the desk for the block, 3 h 39 min with a prompt at its start and end.

A run whose nodes do not report the published configuration ends `invalid` before its window; run the command again with `--retry-failed`. `--config-channel flash` is the old path with a reflash prompt whenever mode or TLS changes.

## N2 power cut in F2

Runs with `fault: node` ask the operator twice.

1. "Cut the power of N2 and press Enter at the same moment." Pull the N2 supply plug, not the USB cable, and press Enter with the other hand. `fault.sh node` records `down` at that moment.
2. After the fault time `fault.sh` records `up`, and the orchestrator asks to restore the power. Plug N2 back in and press Enter. The answer time is kept as `operator_restore_ts`.

N2 must be powered again well before the 300 s recovery window ends, so that it rejoins the network and the broker inside the run.

## After a run

- `python run.py <matrix> --list` prints the plan in run order. A new start skips finished runs; `--retry-failed` repeats failed, incomplete and invalid runs.
- Before leaving the desk: pump supply off, nodes unplugged, `sudo nft list tables` on the hub shows no `agri_fault` table.
