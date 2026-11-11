# Virtual testbed (vCloud Director vApp "agri-iot")

| VM | vCPU / RAM / disk | mgmt-net | Experiment network | Routes |
|---|---|---|---|---|
| access | 1 / 1 GB / 20 GB | 10.20.0.5 | – | – |
| monitoring | 2 / 4 GB / 40 GB | 10.20.0.10 | – | 10.30.0.0/24 via 10.20.0.5, to reach the field hub |
| cloud | 4 / 8 GB / 40 GB | 10.20.0.11 | wan-b 10.10.3.1 | 10.10.2.0/24 and 10.10.1.0/24 via 10.10.3.254 |
| fog | 2 / 4 GB / 30 GB | 10.20.0.12 | field-net 10.10.1.1, wan-a 10.10.2.1 | 10.10.3.0/24 via 10.10.2.254 |
| router | 1 / 1 GB / 20 GB | 10.20.0.13 | wan-a 10.10.2.254, wan-b 10.10.3.254 | ip_forward=1 |
| edge*k* | 1 / 1 GB / 20 GB | 10.20.0.(20+k) | field-net 10.10.1.(10+k) | – |

Two Edge VMs at the start. `infra/inventory.yml` and `infra/edge-new.sh` add more; no code assumes a fixed number. Total quota for N Edge VMs, access VM included: vCPU 10+N, RAM 18+N GB, disk 150+20N GB.

## Networks

mgmt-net is 10.20.0.0/24 with gateway 10.20.0.1 (NSX Edge gateway). SSH, NTP, Prometheus and updates use it. Experiment networks have no gateway, only persistent netplan routes. Fog does not forward IP. Edge VMs reach the cloud only through the Fog broker. Interface names are not fixed in code; `interfaces` in `infra/inventory.yml` maps each network to a name. In this vCD environment the names follow the NIC order:

| NIC | Name | access, monitoring | cloud | fog | router | edge*k* |
|---|---|---|---|---|---|---|
| NIC0 | `ens160` | mgmt | mgmt | mgmt | mgmt | mgmt |
| NIC1 | `ens192` | – | wan-b | field-net | wan-a | field-net |
| NIC2 | `ens224` | – | – | wan-a | wan-b | – |

Check with `ip -br a` after cloning; if the order differs, change `interfaces` in the inventory.

## Common VM setup

Ubuntu Server 24.04 LTS from one template, with Docker and the compose plugin (classic `overlay2` image store, `containerd-snapshotter` off, because cAdvisor v0.49.1 cannot see containers in the containerd store that Docker 29 uses by default; see `infra/README.md`), chrony client (server 10.20.0.10), node_exporter with the textfile collector, ufw, and key-only SSH. Monitoring is the chrony server (`allow 10.20.0.0/24`), target offset below 1 ms. The decision container on an Edge VM is limited to 0.25 CPU and 256 MB.

## Time reference

Latency is `t_actuator - t_sensor`; both stamps come from vsensors on the Edge VM, and `t_decision` comes from the VM that runs the decision service. Outage runs compare the router's `down_ts` and `up_ts` with Edge times and with arrivals on Monitoring. What a run needs is that all VMs agree with each other, not that they agree with UTC. For the whole campaign Monitoring is the only time reference: `infra/chrony/setup.sh server --allow 10.20.0.0/24 --upstream none` makes it serve its own clock with `local stratum 8`, without `orphan` and without any internet NTP source. Every other VM, the router and the field hub take time from 10.20.0.10 only, VMware Tools timesync is off. The clients do not change.

With the internet pool, Monitoring changed source several times an hour (185.125.190.56, .57, .58), the sources differed by 0.5 to 4.4 ms, and while it switched, it fell back to its local clock and the clients showed stratum 11. Each switch moved the reference by milliseconds, and the clients followed it with a lag. A free-running local clock drifts against UTC, but smoothly, and the clients stay within tens of microseconds of it.

Absolute UTC accuracy is not used in any measurement. Monitoring may drift from UTC by some milliseconds per day; this only shifts all timestamps of a run together. If the Monitoring clock is far off when it is set up, `--initial-step` steps it once from the internet pool (`chronyd -q`) and then leaves no internet source in the configuration. Do not step it during a campaign.

The orchestrator records the agreement at the start and end of each run, see `experiments/README.md`, `clock_offset`: for each VM it reads `chronyc -n -c -m tracking sources sourcestats` and takes chrony's filtered offset to 10.20.0.10 (`sourcestats`) and the tracking `System time`; the last raw sample is kept as information only, since a single sample can be off by tens of milliseconds. These are warnings. Whether a run is valid is decided over the measurement window from chrony's own `tracking.log` on the VMs whose clocks stamp the run, with `node_timex_sync_status` as an extra condition (`clock_window`). Monitoring, the reference, is checked with `chronyc tracking` instead (Reference ID `LOCL`, stratum 8, leap `Normal`), since chrony in local mode leaves the kernel's sync flag unset. `node_timex_offset_seconds` is not used: chrony does not drive the kernel PLL, and on the testbed this value stayed near 0 even while the VMs were milliseconds apart. The limit is 1 ms. The `System time` of Monitoring, its offset to UTC, is recorded but not compared.

## SSH access

SSH is allowed only from the access VM and the Monitoring VM. The access VM is the entry point for people, through WireGuard. The Monitoring VM runs the orchestrator, which manages the other VMs over SSH during a campaign. A rule that allowed only the access VM would stop the orchestrator from working, and a jump through the access VM would make a management VM part of every experiment step. `infra/firewall-role.sh` reads both addresses from `infra/inventory.yml`.

## NSX Edge gateway, managed by hand

| Rule | Target | Note |
|---|---|---|
| SNAT | mgmt-net | outbound updates |
| DNAT 195.155.128.158:9443 | 10.20.0.10:443 (monitoring) | panel, `https://195.155.128.158:9443/`. External 443 belongs to another server |
| DNAT 8883 | 10.20.0.11:8883 | no source restriction because the hub address can change; protected by TLS, user and password, ACL, connection limit |
| DNAT UDP 51820 | access | WireGuard |

The environment is moving to NSX-T, and NSX-T has no SSL VPN, so management access uses WireGuard on the access VM (VPN 10.30.0.0/24, clients NATed into mgmt-net). Only management traffic uses it; the hub MQTT traffic does not. The setup script does not depend on the role, so it can run on Monitoring when the quota is short (`access_host` in `inventory.yml`). Keys are generated on each client; the server receives public keys only.

## Network profiles

| Profile | Delay | Jitter | Loss | Rate |
|---|---|---|---|---|
| `good` | 10 ms | ±2 ms | – | – |
| `rural` | 60 ms | ±15 ms normal | 1 % | 2 Mbit/s |
| `poor` (alias `bad`) | 150 ms | ±40 ms normal | 5 % | 512 kbit/s |
| `clear` | – | – | – | – |

netem is applied on both router exits, so RTT is about twice the one-way delay. Outages act on wan-b for 30 s, 2 min or 10 min, publish `agri/status/router`, and the link is always restored on signals.

## Profile validation

`router/validate-profiles.sh` runs on the Fog VM against the Cloud VM, because only that path crosses both router exits. It reads the delay `d`, one-way loss `p` and rate `r` of each profile from `router/profiles.conf`.

| Metric | Measurement | PASS when |
|---|---|---|
| RTT | Mean of 1000 pings | Within ±10 % of 2d |
| Loss | Lost share of the same pings, n = 1000 | Within the 95 % Wilson interval of q = 1 − (1 − p)² for n. With p = 0, between 0 and the top of that interval |
| Bandwidth | iperf3 UDP at 1.2r for at least 20 s, rate at the receiver | At least 0.9r(1 − p) |

Two more rows carry no threshold and have the result `info`: `rtt_mdev_ms`, the mdev of the pings as the measured jitter, with √2 × jitter in `target` for a `normal` profile, √2 × jitter / √3 for a profile without a distribution, and an empty `target` without jitter; and `baseline_rtt_ms`, the mean of 100 pings with the profile removed, measured before it is applied. A profile without a rate limit (`good`) reports the measured bandwidth with the result `info`, not PASS or FAIL. If `ping` or `iperf3` does not run or its output cannot be read, on any profile, the row has the result `error` and the script exits non-zero.

Reading the jitter row: mdev is the combined variation of the two directions; with a normal distribution the jitter of the profile is the standard deviation, and in a profile without a distribution it is a uniform range of ±jitter. Its UDP load is offered at a fixed 100 Mbit/s, so that value is the upper limit of what it can show.

| Profile | 2d | RTT range | q | Loss range, n = 1000 | Bandwidth floor |
|---|---|---|---|---|---|
| `good` | 20 ms | 18 to 22 ms | 0 | 0 to 0.38 % | info |
| `rural` | 120 ms | 108 to 132 ms | 1.99 % | 1.29 to 3.06 % | 1782 kbit/s |
| `poor` | 300 ms | 270 to 330 ms | 9.75 % | 8.06 to 11.75 % | 437.8 kbit/s |

The CSV has `profile, metric, target, measured, lower, upper, result`. A 95 % interval also rejects about 1 in 20 correct measurements, so a single loss FAIL close to a bound is a reason to repeat the run before changing anything.

Separately, the orchestrator reads `wan-profile.sh --status` on the router before each run (`profile_check`). It compares delay, jitter, distribution, loss, rate and limit with the profile definition, fails on any other netem parameter, and generates no traffic. netem keeps its default queue and limit of 1000 packets, and `wan-profile.sh` adds neither a limit nor a child qdisc.

Profiles are applied by delete and add, never by `tc qdisc replace`: on each exit the root qdisc is deleted (a missing one is not an error) and netem is added with every option of the profile. `clear` only deletes, and an outage restores the profile in force the same way. `replace` on an existing netem keeps the rate, the distribution table and the correlations that the new command does not name; in the pilot, `good` runs after `poor` kept 512 kbit/s. Details in `router/README.md`, "Delete, then add".

## Threat model: the field hub on the VPN

The hub stands in a field and joins the WireGuard of the access VM, so it is treated as the VPN peer most likely to be taken over. Monitoring must be able to read its broker and exporters and to drive it during a field campaign, and the hub must not become a way into mgmt-net.

| Threat | Control | Where |
|---|---|---|
| Hub opens connections into mgmt-net | On the access VM, traffic from the hub VPN address passes only with conntrack `ESTABLISHED,RELATED`, everything else is dropped. The rules come ahead of the rule that lets VPN clients into mgmt-net. The one exception is UDP 123 to Monitoring, for chrony | `infra/access/forward-hub.sh`, `ufw-before-forward` |
| Hub opens connections to the access VM | The same rules on traffic to the host itself, without the exception | `ufw-before-input` |
| Hub reaches other VPN clients | `deny routed`, no rule from `wg0` to `wg0` | `infra/access/forward-hub.sh` |
| Other hosts reach the hub through the tunnel | Only Monitoring, only 22, 1883, 9100 and the exporter ports. Checked again on the hub by ufw and DOCKER-USER | `infra/access/forward-hub.sh`, `infra/firewall-role.sh hub` |
| Panel writes to the field | The hub listener for the tunnel has its own password and ACL files, with only the read-only `monitor` user | `broker/hub/mosquitto.conf` |
| Stolen SSH key on the hub | The hub holds no SSH key for Cloud or Monitoring. The orchestrator key stays on Monitoring, and every SSH session to the hub starts there | `docs/field-system.md` |
| False time from the hub to Monitoring | The hub is a client of Monitoring and Monitoring takes nothing from it | `field/prepare-hub.sh` |

What remains:

- A taken-over hub can send UDP to port 123 of Monitoring, which is a chrony exposure limited to that port.
- A taken-over Monitoring VM controls the hub through SSH and `sudo -n` for the listed field scripts. Monitoring already manages every other VM, so this adds no new kind of risk, but it does bring the field system into its reach.
- The hub reaches Cloud at the public address of the NSX Edge gateway on 8883, protected by TLS, user and password, ACL and connection limit. A taken-over hub can read and publish what its `hub` role allows.
- These rules were tested only with `--dry-run` and fake tools, not on a real iptables.
