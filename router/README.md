# router

Network emulation on the Router VM: netem profiles on both exits, outages on wan-b, and byte counters. Specification sections 4.1 and 4.4.

| File | Purpose |
|---|---|
| `setup-router.sh` | One-time setup: `ip_forward`, netem module check, install to `/opt/agri-router`, systemd units |
| `boot.sh` | Run at boot by `agri-router-boot.service`: links up, profile `clear`, offloads off, guard, forwarding, counters |
| `profiles.conf` | Profile table, read by the shell scripts and `lib/validate.py` |
| `wan-profile.sh` | Applies a profile to both exits |
| `outage.sh` | Cuts wan-b and restores it |
| `traffic-counters.sh` | nftables counters to the textfile collector |
| `validate-profiles.sh` | Measures the profiles with ping and iperf3, writes a PASS/FAIL CSV |
| `router.conf` | Paths, addresses and optional interface names |
| `mqtt.env.example` | Broker settings for `agri/status/router`; copied to `/etc/agri-router/mqtt.env`, mode 0600 |

## Setup

Requires the netplan from `infra/`: wan-a 10.10.2.254/24 and wan-b 10.10.3.254/24 with no default gateway. Interface names are found from these addresses. Set `WAN_A_IF` and `WAN_B_IF` in `router.conf` to override this.

```
sudo ./setup-router.sh --install-deps
sudo editor /etc/agri-router/mqtt.env
```

Copy the broker CA to `/etc/agri-router/ca.crt` and set the password of the broker user `router`, whose ACL allows writing `agri/status/router` only. The status messages use the Cloud broker on its mgmt-net address, 10.20.0.11:8883. An address on wan-b cannot work during an outage.

`--install-deps` also installs `linux-modules-extra-$(uname -r)`, because Ubuntu can ship `sch_netem` there. `setup-router.sh` fails when `modprobe sch_netem` fails.

## Profiles

`profiles.conf` columns: name, delay, jitter, distribution, loss, rate; `-` means not set. `alias <name> <profile>` adds a name.

| Command | netem arguments on each exit |
|---|---|
| `wan-profile.sh good` | `delay 10ms 2ms` |
| `wan-profile.sh rural` | `delay 60ms 15ms distribution normal loss 1% rate 2mbit` |
| `wan-profile.sh poor` or `bad` | `delay 150ms 40ms distribution normal loss 5% rate 512kbit` |
| `wan-profile.sh clear` | netem removed |

All options sit in one netem qdisc: netem has its own `rate` option, so no tbf or htb child is needed. With `distribution normal` the jitter is the standard deviation. Without a distribution, as in `good`, netem draws uniformly in ±jitter. tc `mbit` and `kbit` are decimal.

netem shapes egress only, so a round trip through the router sees twice the delay, loss on both legs, and the rate limit once per direction. netem keeps its default queue limit of 1000 packets. When traffic exceeds the rate, this queue adds up to about 6 s of delay at 2 Mbit/s and about 23 s at 512 kbit/s with full-size packets, before packets are dropped.

The last profile applied is saved in `STATE_DIR/profile`. The boot unit resets it to `clear`.

### Delete, then add

Every profile change starts from an empty exit. On each exit `wan-profile.sh` runs `tc qdisc del dev <exit> root`, ignoring the error when there is nothing to delete, then `tc qdisc add dev <exit> root netem <every option of the profile>`. `clear` only deletes. `outage.sh` does the same: the `loss` cut deletes the root and adds `netem loss 100%`, and the restore, in both modes, deletes again and adds the saved profile in full.

The scripts used `tc qdisc replace` before. On an exit that already has netem, the kernel treats `replace` as a change of that qdisc (`netem_change`). It sets the fields that `tc` always sends (delay, jitter, loss, limit) but keeps the rate, the delay distribution table and the correlations when the new command leaves them out. `poor` followed by `good` therefore kept 512 kbit/s and the normal table on both exits, and the pilot's `profile_check` saw `rate_kbit 512.0, expected None`. `router/tests/test_real_kernel.py` shows this on a real kernel.

`tc -j` output differs between iproute2 versions. `tests/fixtures/iproute2-6.1-netem.json` holds the output of iproute2 6.1.0 for `good`, `rural` and `poor` (`poor` copied from the live router). The fake `tc` must print exactly this, and on a real kernel `test_kernel_json_equals_the_live_iproute2_fixture` compares `tc -j` with it, so a renamed field such as `celloverhead` fails a test.

After each add, `STATE_DIR/netem.<exit>` holds `<handle> <profile> <distribution>`, for example `8003: poor normal`. The kernel does not report the distribution table, so this record is how the distribution is checked: a root qdisc with the recorded handle is the one added last, with exactly that profile. A delete removes the record.

`wan-profile.sh --status` changes nothing and prints, for both exits, the root qdisc from `tc -j qdisc show dev <exit> root` and the record, as one JSON object. The orchestrator's `profile_check` reads it, see `experiments/README.md`.

## Outage

`outage.sh <seconds> [link|loss]` acts on wan-b only.

| Mode | Cut | Seen by the sender |
|---|---|---|
| `link` (default) | `ip link set down` | ICMP net unreachable from the guard table |
| `loss` | `netem loss 100%` | Silence, timeouts only |

Without the guard table, packets toward a downed wan-b would follow the default route out of the mgmt NIC.

- The saved profile is reapplied to wan-b when the outage ends, in both modes. wan-a is never touched.
- `agri/status/router` carries exactly `node, ts, wan_state, queue_len`. `queue_len` is always 0.
- The down message is published in the background, so the duration runs from the cut even if the broker hangs. Each publish is limited to `MQTT_PUBLISH_TIMEOUT_S`, default 5 s.
- The up message is attempted after the link is back. It is sent after the down publish has finished, so restore can take up to the publish limit longer on a dead broker, with the link already up.
- A publish failure is logged and never changes the outage or the exit code.
- The password goes to `mosquitto_pub` through a temporary 0600 config file, not the command line.
- On INT, TERM, HUP and QUIT the link and profile are restored once, and further signals are ignored until this is finished. SIGPIPE is ignored, so a closed SSH session cannot kill the script with the link down.
- stdout gets `wan_state=down ts=<epoch>` and `wan_state=up ts=<epoch>`. Logs go to stderr.

SIGKILL cannot be caught. `STATE_DIR/outage` then stays behind with a dead pid. The next `outage.sh` or `wan-profile.sh` brings the link up and reapplies the saved profile, and a reboot also clears it.

A shell started with a signal already ignored cannot trap it. Stop a background outage with TERM: a non-interactive `&` ignores INT and QUIT, and `nohup` ignores HUP.

## Exit codes

| Code | `wan-profile.sh` | `outage.sh` |
|---|---|---|
| 0 | Applied | Finished, link and profile restored |
| 1 | tc failed, no interface with the address, or not root | Link could not be cut, or not root |
| 2 | Invalid arguments or configuration | Invalid arguments or configuration, nothing touched |
| 3 | An outage is active, nothing changed | An outage is active, nothing changed |
| 4 | | Link or profile not restored, marker kept |
| 129, 130, 131, 143 | | HUP, INT, QUIT, TERM received, restored |

`setup-router.sh`, `boot.sh` and `traffic-counters.sh` use 0, 1 and 2 the same way.

## Counters

`traffic-counters.sh load|export|show`. Every 5 s `agri-router-exporter.timer` writes `TEXTFILE_DIR/agri_router.prom`:

```
agri_wan_tx_bytes_total{iface="wan-a"} 2000
agri_wan_tx_bytes_total{iface="wan-b"} 4000
agri_wan_rx_bytes_total{iface="wan-a"} 1000
agri_wan_rx_bytes_total{iface="wan-b"} 3000
agri_router_profile_info{profile="rural"} 1
```

The `iface` label is the logical link name, not the NIC name, because NIC names differ between VMs. Bytes are IP-layer bytes. tx is counted in postrouting, before netem, so packets netem then drops are included: in `loss` mode tx on wan-b keeps growing during an outage. If the table cannot be read, the file is removed, so the series disappears and does not freeze. Counters restart at 0 on `load` and at boot; use `rate` or `increase`. `agri_router_profile_info` names the profile saved by `wan-profile.sh` in `STATE_DIR/profile` (`clear` when none or invalid), so the panel can compare it with the profile the orchestrator expects. It is written only together with the counters.

## Validation

`validate-profiles.sh` runs on the Fog VM, because only that path crosses both exits. It needs `python3`, `ping`, `iperf3`, and `iperf3 -s` on the Cloud VM with its port open on wan-b.

```
./validate-profiles.sh --router-ssh USER@10.20.0.13
./validate-profiles.sh --current rural
```

`--router-ssh` sets `clear` and measures the baseline before each profile, applies the profile and measures it, and sets `clear` at the end, also when interrupted. It needs SSH from Fog to the router with `sudo -n`. If the firewall role does not allow this, apply one profile by hand on the router and use `--current NAME`. That mode cannot remove the profile, so it has no `baseline_rtt_ms` row.

Other options: `--target` (10.10.3.1), `--profiles a,b`, `--count` (1000), `--interval` (0.2), `--udp-time` (20, the minimum), `--no-limit-udp-bps` (100000000), `--iperf-port` (5201), `--settle` (3), `--out DIR`, `--dry-run`.

The CSV `testbed-validation.csv` has `profile, metric, target, measured, lower, upper, result`. `result` is `PASS`, `FAIL`, `info` or `error`. `info` is only for a value that was measured and has no threshold. `error` means `ping` or `iperf3` did not run or their output could not be read, on any profile, and `measured` is empty. All pings lost is a measurement: `rt_loss_pct` and `rtt_avg_ms` are `FAIL`, and `rtt_mdev_ms` is `error`, because no value exists. Exit code: 0 no FAIL and no error, 1 at least one FAIL or error or a failed profile switch, 2 invalid arguments.

The criterion is in `docs/testbed.md`. With `d`, `p` and `r` the delay, one-way loss and rate of the profile in `profiles.conf`:

| Metric | Measurement | Target | Accepted |
|---|---|---|---|
| `rtt_avg_ms` | 1000 pings, Fog to Cloud | 2d | ±10 % |
| `rt_loss_pct` | The same pings | q = 1 − (1 − p)² | 95 % Wilson interval of q for n sent pings |
| `udp_rx_kbit` | iperf3 UDP at 1.2r for 20 s, receiver side | r(1 − p) | At least 0.9r(1 − p) |
| `rtt_mdev_ms` | mdev of the 1000 pings, the measured jitter | √2 × jitter with `normal`, √2 × jitter / √3 without a distribution, empty without jitter | `info`, no threshold |
| `baseline_rtt_ms` | 100 pings with the profile removed, before it is applied | None | `info`, no threshold |

Without a rate limit, UDP is offered at `--no-limit-udp-bps`, so the reported value cannot exceed that rate. The functions `rtt_bounds`, `mdev_target`, `round_trip_loss`, `wilson_interval`, `udp_offered_bps` and `udp_floor_bps` in `lib/validate.py` hold these calculations.

## Not carried over

`capture.sh`: packet captures fed no table or figure, and the WAN bytes that differ between placements already come from the counters. The forward-path, packet and info metrics, single-link profiles, and outages on wan-a are also gone, because the specification does not ask for them.

## Tests

The tests run the scripts with fake `tc`, `ip`, `nft`, `iptables`, `ethtool`, `ping`, `iperf3`, `ssh`, `mosquitto_pub` and `id` on `PATH`. The fake `tc` accepts only the netem grammar of tc-netem(8). The fake `nft` rejects `fwd` as a chain name, quoted or not, as nft 1.0.9 on Ubuntu 24.04 does, so the guard forward chain is `guard_fwd`. When the real `nft` is installed and the tests run as root, the boot rulesets are also checked with `nft -c -f -`; otherwise those tests are skipped. No real kernel, network or broker is used. They need bash; on Windows, Git Bash, or set `ROUTER_TEST_BASH`.

Linux: `python3.12 tools/run_tests.py router`

Windows: `py -3.12 tools\run_tests.py router`
