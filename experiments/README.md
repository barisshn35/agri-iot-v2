# experiments

Experiment orchestrator. The field target is described in "Field target". For the virtual testbed it runs on the Monitoring VM, drives the other VMs by SSH with the repository scripts, and writes one folder per run. Specification section 4.5. `analysis/` reads what is described under "Run data layout".

```
python run.py matrices/pilot.yml --dry-run
python run.py matrices/pilot.yml
python run.py matrices/full.yml --limit 20
```

Setup on the Monitoring VM, from a checkout of the repository:

1. `python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt`
2. `cp env.example.yml env.yml` and adjust it. The file is ignored by git.
3. Create the `orchestrator` user on both brokers, see `broker/README.md`. Put each password in its own file, mode 0600, at `brokers.<name>.password_file`, and the project CA at `brokers.cloud.ca_file`.
4. Install an SSH key for `ssh.user` on Cloud, Fog, Router and every Edge VM. The same checkout must be at `paths.repo_dir` on Cloud, Fog and the Edge VMs.
5. On the Router VM, give `ssh.user` password-less `sudo` for `/opt/agri-router/*.sh` and `pkill`. `setup-router.sh` does not write a sudoers rule. Every router command uses `sudo -n`.
6. Run `router/validate-profiles.sh` before a campaign.

## SSH

The orchestrator connects directly to the mgmt address of each VM. `infra/firewall-role.sh` allows SSH from the access VM and the Monitoring VM on every VM. Addresses and the number of Edge VMs come from `infra/inventory.yml`, never from this folder. Commands for the Monitoring VM itself (clock offset, own version) run locally without SSH.

## Environment file

| Key | Default | Meaning |
|---|---|---|
| `inventory` | `../infra/inventory.yml` | Relative to the environment file |
| `data_dir` | `data` | Relative to `experiments/`. `--data` overrides it |
| `ssh.user`, `ssh.identity_file`, `ssh.connect_timeout_s`, `ssh.options` | `agri`, none, 10, none | |
| `paths.repo_dir` | `~/agri-iot-v2` | Checkout on the VMs |
| `paths.router_dir` | `/opt/agri-router` | Installed router scripts |
| `paths.labels_csv` | `/var/lib/agri-iot/vsensors/labels.csv` | On each Edge VM |
| `brokers.fog.user`, `.password_file` | `orchestrator` | Address from the inventory: Fog mgmt, `fog_monitor_listener_port`, 1884 |
| `brokers.cloud.user`, `.password_file`, `.ca_file` | `orchestrator` | Cloud mgmt, port 8883, TLS |
| `prometheus.url` | `http://127.0.0.1:9090` | |
| `prometheus.step_s` | 10 | Step of range queries, the cAdvisor scrape interval |
| `state_dir` | `state` | Relative to `experiments/`. See "Live state" |
| `textfile_dir` | empty, no file | node_exporter textfile folder. The example has `/var/lib/node_exporter/textfile_collector` |
| `panel_internal_url` | empty, check skipped | Full URL of the panel endpoint. The example has `http://127.0.0.1:8081/api/internal/broker-state` |

Unknown keys are refused. A real run refuses to start when a broker password file is missing or empty. MQTT client ids are `orchestrator-fog` and `orchestrator-cloud`, with persistent sessions inside a run. The brokers are infrastructure and are never restarted by a run, so the `reset` phase empties these sessions, and those of the services, before every run (see "Broker sessions"). A message of another run that still arrives is counted as `foreign_run` and makes the run `invalid`.

## Broker sessions

Before `services` the orchestrator empties the broker sessions of every client id the experiment uses, on Fog and on Cloud: `vsensors-<edge>`, `gateway-<node>`, `gateway-<node>-up`, `gateway-<node>-sync` (the upstream sync forwarder, named by `agri_common.sync.forwarder_client_id`) and `decision-<node>` for every Edge VM, `fog` and `cloud`, and `orchestrator-fog`, `orchestrator-cloud`. For each id it connects with its own broker user from `brokers`, MQTT 3.1.1 with `clean_session=true`, and disconnects. Mosquitto then discards the stored session of that id with its subscriptions and queued messages. An id without a session gets one that ends with the disconnect, so ids that never use this broker do no harm.

A broker that refuses the first clean connection is not tried further, and any id without a connection within 10 s fails the run before `services`. Mosquitto ties a session to the client id, not to the user, and the ACL does not limit client ids, so the `orchestrator` user can do this. This was not run against a live broker; the check below would show it if it did not work.

Then the queues are checked through Prometheus, which scrapes `mosquitto-exporter` (`$SYS` of each broker, published every 10 s): `broker_store_messages_count - broker_retained_messages_count` must be 0 for `vm` `fog` and `cloud`, from a sample scraped at least 10 s after the purge. Up to 12 attempts are made 5 s apart. Messages left besides the retained ones fail the run. No fresh sample is the gap `session_queue_unverified`. `broker_clients_disconnected` above 0 means persistent sessions of clients outside this list, for example the hub, and is only a warning.

Sessions stay persistent during a run. A service that loses its broker during an outage keeps its session, and messages queued for it are delivered when it comes back. The purge only runs in `reset`, so store-and-forward inside a run is unchanged.

At the end, `messages.foreign_run` counts messages whose `msg_id` belongs to another run. Above 0 makes the run `invalid`, with the count in `error`.

## Command line

| Option | Effect |
|---|---|
| `--dry-run` | Prints the plan, `conditions`, `runs`, `estimated_total_s`, `estimated_total` and the commands. Connects to nothing and writes nothing |
| `--detail N` or `all` | Runs whose commands `--dry-run` prints, default 1 |
| `--list` | Plan with run id, seed and duration of each run |
| `--yes` | No confirmation |
| `--retry-failed` | Also runs `failed`, `incomplete` and `invalid` runs again. `interrupted` always runs again |
| `--only RUN_ID...`, `--limit N` | A part of the pending runs |
| `--env`, `--data` | Environment file, data root |

Exit codes: 0 all runs `ok`, 1 some run not `ok` or the campaign stopped, 2 bad matrix, environment or state file, 130 stopped by the operator.

## Matrices

`matrices/pilot.yml`: 10 runs, 44 min 30 s estimated. Latency: `arch{edge,fog,cloud}` × `profile{good,poor}` × 10 devices, 6 runs. Outage: `arch{fog,cloud}` × `store_forward{true,false}` × 30 s, 4 runs, so the verification of store-and-forward off runs in the pilot.

`matrices/full.yml`: 324 runs in 108 conditions, estimated 3 d 6 h 0 min. The specification says about 330 and about 3 d 7 h; the old matrix reached those with six energy runs that now belong to field F1.

The factor with two levels in the `latency` family, the 2 in 3 x 3 x 5 x 2, is `interval_s {5, 1}`: the time between two readings of one virtual sensor, 5 s or 1 s. Together with `devices` it sets the message load, so 1000 devices give 200 or 1000 messages per second. The old matrix had the same two levels as `rate_hz {0.2, 1.0}`. `interval_s` replaced it in M5, because the specification states the range as an interval of 1 to 5 s. The specification's sentence on the matrix names architecture, profile and device count, and its total of about 330 runs needs this factor: 3 x 3 x 5 x 3 x 2 = 270 of them.

The virtual energy family is in the old repository only. Its `full.yml` had six extra runs (`power_mode {continuous, local}` x 3 repeats, 10 min each, operator-assisted) that measured ESP32 power. This repository never had them: they were left out when the orchestrator was written in M5, commit `027e39d` of 2026-11-03. The reason is that a virtual run has no ESP32, so the family would stop the virtual campaign for a physical measurement. The specification assigns node energy to the field system (section 4.7, matrix `field-f1`, architecture x TLS, 3 x 15 min), and its section 4.5 names only the latency and outage families for `full`. This is why `full` has 324 runs where the specification says about 330: 330 - 6 = 324.

| Family | Factors | Conditions | Runs |
|---|---|---|---|
| `latency` | `arch{edge,fog,cloud}` × `profile{good,rural,poor}` × `devices{10,50,100,500,1000}` × `interval_s{5,1}` | 90 | 270 |
| `outage` | `arch{edge,fog,cloud}` × `outage_s{30,120,600}` × `store_forward{true,false}`, `rural`, 100 devices, 5 s | 18 | 54 |

`matrices/sync.yml`: 90 runs in 30 conditions, estimated 23 h 49 min 30 s, every run with `sync: true` (upstream sync on, `docs/upstream-sync.md`). Same seed, timing, repetitions, `anomaly_rate`, `time_scale` and randomized round order as `full.yml`. Each run is the twin of a `full.yml` run: the same factors and the same experiment name, so the run id differs only by `-sy1`.

| Family | Factors | Conditions | Runs |
|---|---|---|---|
| `latency` | `arch{edge,fog}` × `profile{good,rural,poor}` × `(devices, interval_s){(100, 5), (500, 5), (50, 1)}` | 18 | 54 |
| `outage` | `arch{edge,fog}` × `outage_s{30,120,600}` × `store_forward{true,false}`, `rural`, 100 devices, 5 s | 12 | 36 |

`matrices/procml.yml`: 36 runs in 18 conditions, estimated 8 h 3 min, own seed, randomized round order. Experiment `latency`, `profile` `good`, store-and-forward on, sync off, `arch{edge,fog,cloud}` × `(devices, interval_s){(10, 5), (50, 5), (100, 5)}`: `anomaly_mode: process` with 3 repetitions (27 runs) and `anomaly_mode: thread` as control with 1 repetition (9 runs). See "Anomaly process campaign".

A matrix has `name`, `seed`, `randomize`, `defaults` (`repetitions`, `anomaly_rate`, `timing`, `outage_mode`) and `experiments`, each with `name`, `factors` and optional overrides. Durations accept `30`, `30s`, `2m`, `1h`. Unknown keys are refused.

Factors: `arch`, `profile`, `devices`, `interval_s`, `outage_s` (default 0), `store_forward` (default `true`), `sync` (default `false`), `anomaly_mode` (`thread` or `process`, default `thread`). All levels of `factors` are crossed. An experiment may add `points`, a list of mappings that each fix the same set of factors, such as `{devices: 100, interval_s: 5}`. Each point is crossed with the levels of the other factors, so pairs that are not a full cross can be named. A factor is either in `factors` or in `points`, not both. An experiment name may appear more than once, for example with other repetitions; run ids must stay unique.

| Timing key | Meaning |
|---|---|
| `warmup_s` | Fleet running, before the window |
| `measure_s` | Window of a run without an outage, 600 in `full` |
| `outage_at_s`, `recovery_s` | Window of an outage run: `outage_at_s`, the outage, then `recovery_s` |
| `drain_s` | After the fleet stops, while results still arrive |
| `cooldown_s` | After the services stop |
| `overhead_s` | Used only for the estimate: SSH, placement, collection |

`time_scale` is 360 in both matrices, passed as `TIME_SCALE`. A result exists only per valve command, so this setting decides the number of latency samples. Measured offline with the real `vsensors` model and decision rule, 200 seeds per row, `anomaly_rate` 0.02:

| Run | `TIME_SCALE` 60 (service default) | `TIME_SCALE` 360 |
|---|---|---|
| One device, 600 s window, 5 s interval | mean 1.03 results | mean 2.92 |
| One device, 120 s window, 5 s interval | mean 0.12 | mean 1.00 |
| 10 devices, 600 s, 5 s | mean 10.3, min 2 | mean 29.2, min 17, p5 23 |
| 10 devices, 600 s, 1 s | mean 11.7, min 4 | mean 31.0, min 17, p5 25 |
| 10 devices, pilot 120 s window after 30 s warm-up | mean 1.1, zero results in 84 of 200 runs | mean 8.9, min 3, zero in 0 of 200 |

360 gave the highest mean at a 600 s window of the values tried from 60 to 900. Above it the mean falls: a 60 s hold spans so many simulated hours that the soil dries below 45 % before the close is allowed, and the valve stays open. A simulated day lasts 240 s real time. The value is the same in all runs, so placements stay comparable. Individual 10-device runs can still fall below 30.

The same offline model with the real Isolation Forest, 40 devices at 5 s, 600 s, shows anomaly detection near chance at both values: F1 0.037 at 60, 0.028 at 360. Recall falls from 0.56 to 0.08 and false positives from 1779 to 284. The analysis should not present anomaly scores from these windows without this caveat.

`anomaly_rate` is 0.02 in both matrices, the same as the contamination of the Isolation Forest, so `labels.csv` has content. The specification gives no value. This is a choice to review.

Run id: `<experiment>-<arch>-<profile>-n<devices>-i<interval>[-o<outage_s>][-sf<0|1>][-sy1][-ap1]-k<rep>`, `rep` counted from 0, at most 48 characters, the `RUN_ID` rule of `services/vsensors`. `-sy1` is added only when `sync` is `true` and `-ap1` only when `anomaly_mode` is `process`, so the run ids, seeds and plan of a matrix without `sync` are those it had before the factor existed. It appears in every reading as `msg_id` `<run_id>.<device_id>.<seq>`. Seed: the first 31 bits of `sha256("<matrix seed>:<run id>")`, so it does not depend on the order.

Order: repetition k of every condition forms round k, and each round is a permutation seeded with the matrix seed. The first round finishes before the second starts. The state file stores the plan, so a resumed campaign keeps its order.

## Life of a run

The phases below are the only states of the run loop, apart from `idle` in `state/current.json`. `agri_exp.orchestrator.PHASES` lists them. Each transition goes through `Orchestrator._phase`, which stores the time in `meta.json`, writes `phase` to the state file, and calls the `on_phase(run_id, phase, ts)` callback.

| Phase | Action |
|---|---|
| `versions` | Git heads, hashes of the files installed under `paths.router_dir`, first clock offsets |
| `profile` | `sudo -n wan-profile.sh <profile>`, then `sudo -n wan-profile.sh --status` is compared to `router/profiles.conf`. A mismatch fails the run here, before `reset` |
| `reset` | Edge VMs, Fog, Cloud: `bash switch-placement.sh <P> --vm <role> --reset-state --no-up`. Removes by name every architecture service of that VM (`vsensors`, `gateway`, `decision`), their `/data` volumes (`gateway-data`, `decision-data`) and `labels.csv`. `mosquitto`, `mosquitto-exporter` and `cadvisor` are never named, stopped or removed. Then `docker ps -a` on each VM: every infrastructure container of that stack (Edge: `cadvisor`; Fog, Cloud: `mosquitto`, `mosquitto-exporter`, `cadvisor`) must be `running` and `(healthy)`, otherwise the run fails before `services`. The result is `infra_check`. Then the broker sessions are emptied and checked, see "Broker sessions". The result is `session_purge` |
| `services` | Cloud, Fog, Edge VMs: `bash switch-placement.sh <P> --vm <role> --metrics --no-fleet --net-profile --gateway-publisher --store-and-forward --set ... --no-infra --wait`, which starts only the architecture services of `P` (`up -d --no-deps`). Then `docker ps` on each of them, filtered on the `agri-<role>` project: a container that is neither in `placement.tsv` for `P` and that VM nor an infrastructure container (`mosquitto`, `mosquitto-exporter`, `cadvisor`) fails the run before the capture and the fleet start, and so does an unreadable `docker ps`. The result is `placement_check` |
| `capture` | Subscribes to both brokers before any reading exists |
| `fleet` | `bash compose.sh --vm edge up -d vsensors` on each Edge VM |
| `warmup` | Waits `warmup_s`, and asks the panel for its broker state before it ends |
| `measure` | Reads router counters, waits `measure_s` or `outage_at_s` |
| `outage` | Outage runs only: `sudo -n outage.sh <s> <mode>`, blocks until it ends |
| `recovery` | Outage runs only: waits `recovery_s` |
| `fleet_stop` | Window end, reads router counters, `compose.sh --vm edge stop vsensors`. The 30 s stop grace lets SIGTERM flush `labels.csv` |
| `drain` | Waits `drain_s`. Its end is the `final` moment of `service_metrics.csv` |
| `capture_stop` | Leaves both brokers |
| `teardown` | `bash stop-services.sh --vm <role>`: stops the architecture services of that VM by name, never the infrastructure. Then `cooldown_s` |
| `collect` | Writes the data files and decides the status |

Devices are split evenly over the Edge VMs in inventory order, earlier VMs taking the remainder. Store-and-forward on is `--gateway-publisher sf_queue --store-and-forward on`; off is `direct` and `off` on every VM.

Every run passes `--set UPSTREAM_SYNC=on` when `sync` is `true` and `--set UPSTREAM_SYNC=off` otherwise. With `on`, the expected containers and the `placement_check` also take the rows of `infra/compose/placement-sync.tsv`, today `fog/gateway` in the `edge` placement. The capture subscribes to `sync/event/+` and `sync/summary/+` on the Cloud broker in every run, so sync messages in a run without sync are seen too.

A run with `anomaly_mode: process` also passes `--set ANOMALY_MODE=process`. Both modes run with the default memory limits; on Edge the decision container keeps 256m, which the Linux measurement shows to be enough (`services/decision/README.md`). A `thread` run passes nothing, so its commands are those of a matrix without the factor, and the compose default `thread` applies.

### Outage

Outage times come only from the stdout of `outage.sh`, `wan_state=down ts=<epoch>` and `wan_state=up ts=<epoch>`, never from the local clock.

| Exit | Meaning | Result |
|---|---|---|
| 0, both times | Normal | Continues |
| 0, a time missing | Output broken | Gap `outage_times`, status `incomplete` |
| 1, 2, 3 | Runtime, usage, outage active | `failed` |
| 4 | Link or profile not restored | `failed`, and the campaign stops, because later runs would measure a broken network |
| 129, 130, 131, 143 | Signal from outside, restored, outage cut short | `failed` |
| 124 | No end after duration + 120 s | TERM sent, `failed` |
| Other, such as SSH 255 | Session lost | TERM sent, `failed` |

### Stopping

Ctrl+C and SIGTERM: if an outage runs, it gets TERM through `sudo -n pkill -TERM -x outage.sh`, because `outage.sh` ignores a closed SSH session. Then the capture stops, `wan-profile.sh clear` (retried on exit 3), the fleets stop and the architecture services of every VM stop (`stop-services.sh`); the infrastructure keeps running. The run gets status `interrupted` and runs again on the next start. A failed run takes the same reset. Three `failed` runs in a row stop the campaign. The end of a campaign also resets.

A killed orchestrator cannot reset. On the next start the run found as `running` becomes `interrupted` and runs again. Its `reset` phase cleans the stacks; `outage.sh` restores the link by itself when its time ends.

## Run status

Exactly `ok`, `invalid`, `incomplete`, `failed`, `interrupted`. The first rule that holds wins.

| Status | When |
|---|---|
| `interrupted` | Stopped by the operator, or the orchestrator died |
| `failed` | A step failed, the lifecycle did not finish |
| `invalid` | The metrics contradict the store-and-forward setting, a store-and-forward-off run cannot be verified, the panel held a broker connection or could not be asked, `messages.foreign_run` is above 0, or a clock on the timestamp path was 1 ms or more off, followed another reference, or was unsynchronised during the window |
| `incomplete` | At least one entry in `gaps` |
| `ok` | None of these |

`meta.json` of `invalid` and `incomplete` runs still has `gaps`, and the data files are complete as far as they could be read.

Store-and-forward verification, for each `gateway` and `decision` in `placement.tsv`, by instant query at the window start, and again at the window end if a series was missing:

| Service | `off` needs | `on` needs |
|---|---|---|
| `gateway` | `gw_info{publisher="direct",placement=<P>}`, `sf_store_enabled` 0 | `publisher="sf_queue"`, 1 |
| `decision` | `decision_info{store_and_forward="off",placement=<P>}`, `sf_store_enabled` 0 | `"on"`, 1 |

Series present with another value: `invalid` in both modes. Series missing: `invalid` for `off`, gap `store_forward_unverified` for `on`.

Gap kinds, each `{"kind", "detail"}` in `meta.json`:

| Kind | Cause |
|---|---|
| `broker` | A broker never connected, or was not connected at the end. Disconnects with a working end are only warnings, since the session is persistent |
| `container_series` | A container from `placement.tsv` has no CPU or no memory series. `missing_containers` lists them |
| `prometheus` | A query failed twice |
| `service_counters` | A required metric has no sample between the window start and the `final` moment, see below |
| `router_counters` | `traffic-counters.sh show` unreadable, or a counter went backwards |
| `clock_offset` | `chronyc` unreadable on a VM |
| `outage_times` | `outage.sh` printed no times |
| `store_forward_unverified` | See above |
| `clock_window` | For a VM on the timestamp path: no `tracking.log` update in the window, `tracking.log` unreadable, or no `node_timex_sync_status` series; for Monitoring on the path: `chronyc tracking` unreadable at the start or end |
| `session_queue_unverified` | No `mosquitto-exporter` sample of Fog or Cloud newer than the purge plus 10 s within about a minute, so the empty queue could not be shown. The purge itself ran |

These are warnings, and do not change the status: missing labels from an Edge VM, dropped anomaly scoring, clock offset above 1 ms at the start or end, or during the window off the timestamp path, no result records, unknown containers, missing overhead series, an old `labels.csv` after the reset.

Clock check: Monitoring is the time reference, see `docs/testbed.md`, "Time reference". It has two parts.

At the start and end of a run the orchestrator runs `chronyc -n -c -m tracking sources sourcestats` on every VM in `clock_vms` (stack VMs, router, Monitoring). Each run reads its own values: the start in `versions`, the end in `collect`; nothing is carried over. For a VM other than Monitoring, `offset_ms` is chrony's filtered estimate of the offset to 10.20.0.10, the `Offset` column of `sourcestats`, with its `Std Dev` as `std_dev_ms`. `system_offset_ms` is the tracking `System time`. The last raw sample of `sources` is kept only as `last_sample_ms`: one sample can be off by tens of milliseconds, for example after a delayed packet, and chrony's filter drops it. The VM is `ok` when it tracks 10.20.0.10 (tracking reference and `*` in `sources`), the leap status is `Normal`, and both `|offset_ms|` and `|system_offset_ms|` are below 1 ms. Monitoring has `offset_ms` 0 by definition; its `System time`, the offset to UTC, is kept as `system_offset_ms` and not compared. These readings only give warnings: `clock: <vm> at <moment> offset to monitoring <x> ms, std dev <y> ms, system <z> ms`, `clock: <vm> at <moment> has no sourcestats for monitoring`, `clock: <vm> at <moment> does not track monitoring`, `clock: monitoring at <moment> follows <source>, not its local clock`, `clock: monitoring at <moment> not synchronised`.

The validity check covers the measurement window and uses chrony's own tracking log. Every chrony configuration from `infra/chrony/setup.sh` has `log tracking statistics`, so chronyd appends one line per clock update to `/var/log/chrony/tracking.log`: date and time (UTC), reference IP, stratum, frequency, skew, offset (s), leap, combined sources, offset standard deviation (s), and more. In `collect` the orchestrator reads, over SSH, the lines of `tracking.log.1` and `tracking.log` between the window start and end on every VM in `clock_vms` except Monitoring, and keeps the updates inside the window. For each VM: every update must name the Monitoring address (10.20.0.10) as reference, the largest `|Offset|` must be below 1 ms, and there must be at least one update. Monitoring is the reference itself and has no update to check (`basis` `chronyc tracking`). Its own check uses the `chronyc tracking` reads from the start and end of the run (`clock_offset`): Reference ID `7F7F0101` (`LOCL`), stratum 8 and leap `Normal`, as set by `setup.sh server --upstream none`.

`node_timex_sync_status` stays as an extra condition on every VM except Monitoring: from Prometheus, at the window end over the window length, the orchestrator reads its `min_over_time` per VM (node_exporter `timex` collector, `job="node"`, scraped every 5 s; it needs `rtcsync`, which both templates set). `node_timex_offset_seconds` and `node_timex_estimated_error_seconds` are recorded as information only. The result is `clock_window`.

Monitoring's `node_timex_sync_status` is recorded but not checked. With `local stratum 8` and no source, chronyd never clears the kernel's `STA_UNSYNC` flag, so the value stays 0 on a correctly working reference. A step or jump of Monitoring's own clock needs no separate check: every client then sees it as an offset to its reference, so it shows up in their `tracking.log`.

As information only, `clock_window` also says where an offset of 1 ms or more came from. Each VM records `over_threshold_from` and `over_threshold_to`, the first and last update at or above 1 ms. When several VMs crossed it in overlapping intervals (with 64 s tolerance, one `maxpoll 6` poll), `reference_jump_suspected` is `true`: a jump of the reference, or of the host under all VMs, is the likely cause. When only one VM crossed it, `vm_jump_suspected` names that VM. Neither changes the status.

On the timestamp path, another reference, an offset of 1 ms or more, or sync status 0 makes the run `invalid`, as does a Monitoring whose `chronyc tracking` shows another Reference ID, stratum or leap. No update in the window, an unreadable `tracking.log`, no `node_timex_sync_status` series, or an unreadable `chronyc tracking` on Monitoring makes it `incomplete` with the gap `clock_window`. Off the path all of these are warnings (`clock window: ...`).

The timestamp path, from the code: `t_sensor` and `t_actuator` are stamped by vsensors on the Edge VMs, `t_decision` by the decision service, so the path is every Edge VM plus the VM that runs `decision` in `placement.tsv` (`edge`: the Edge VMs, `fog`: Edge VMs and Fog, `cloud`: Edge VMs and Cloud; Fog only forwards in `cloud`). Outage runs add the router, whose clock stamps `down_ts` and `up_ts`, and Monitoring, whose `rx_ts` the recovery time compares with them.

`node_timex_offset_seconds` is not used for validity. chrony does not drive the kernel PLL, so the value stays near 0 whatever chrony sees: on the live testbed `max_over_time(abs(node_timex_offset_seconds)[24h:1m])` was about 0 on every VM, also on a day when the VMs were milliseconds apart while Monitoring followed internet NTP. `tracking.log` is rotated by the package's `/etc/logrotate.d/chrony` (`/var/log/chrony/*.log`, then `chronyc cyclelogs`), so a window across a rotation is still covered by `tracking.log.1`.

Required metrics: on each `decision`, `decision_anomaly_dropped_total`, `decision_ack_timeouts_total`, `sf_lost_messages_total`, `sf_dropped_messages_total`, `sf_drain_seconds`; on each `gateway`, the three `sf_` ones; on each `vsensors`, `vs_messages_published_total`. At `final` each is the last sample since the window start, so a `vsensors` container stopped in `fleet_stop` still counts.

## Profile check

After `wan-profile.sh <profile>` the orchestrator runs `sudo -n wan-profile.sh --status` on the Router VM, without traffic, and compares it to the row of `router/profiles.conf` in its own checkout. The answer has both exits, each with the root qdisc from `tc -j qdisc show` and the record of the last add (`<handle> <profile> <distribution>`). Devices are not named, because interface names are not fixed. For each exit:

- the root qdisc is netem;
- delay, jitter (JSON seconds), loss (JSON fraction) and rate (JSON bytes per second) equal the profile within 0.1 %, and a profile without loss or rate must show none;
- `limit` is 1000;
- the root handle equals the recorded handle, and the record names the same profile (aliases resolved) and its distribution, `-` or `normal`. The kernel does not report the distribution table, so the record of the add that created this very qdisc stands in for it;
- every other field must be zero or false: delay and loss correlation, `rate` `packetoverhead`, `cellsize` and `celloverhead`, `ecn`, `gap`, and any other option or sub-field `tc` prints, at any depth. A non-zero value fails. `seed` is ignored: newer kernels report a random seed even when none was set, and it does not change the profile.

`router/tests/fixtures/iproute2-6.1-netem.json` holds the JSON of iproute2 6.1.0 for `good`, `rural` and `poor`; `poor` is copied from the live router. The profile check is tested against it, and the router tests compare both the fake `tc` and, in CI, the real kernel with it.

A difference, an exit without netem, a failing or non-JSON `--status` gives `fail`. The run then stops at once, before `reset`, as `failed`, with `network profile not as planned before the measurement: <detail>` in `error`; nothing is measured. The check confirms the configuration only; `router/validate-profiles.sh` measures the behaviour.

## Non-interference check

The panel must hold no broker connection during a run, because an extra subscriber loads the Fog or Cloud VM depending on the placement. Before the warm-up ends the orchestrator asks `panel_internal_url`, which answers `{"connected": bool, "brokers": {"fog": bool, "cloud": bool, "hub": bool}}`. The panel closes its connections after it sees a non-idle phase, so up to 5 attempts are made 2 s apart, inside the warm-up. Any connection, an unreachable panel or an unusable answer after the last attempt makes the run `invalid`, with the reason in `meta.json`. An empty URL records `skipped`.

## Live state

Indicative only, for the panel. Statistics come from `analysis/`. The panel mounts `state/` read only. Files are written to a temporary file in the same folder and renamed, mode 0644. A write failure only warns and never stops a run. `state/.gitignore` keeps the folder in the repository and the outputs out of it.

### state/progress.json

Written next to `current.json` by both orchestrators, never in a dry run, so the dry-run output stays the same. The panel reads it for the step timeline, checks, operator wait, last error and ETA; `docs/monitoring.md`, section State files, has the fields. `agri_exp.progress.Progress` writes it atomically and only logs a failure.

### state/current.json

```
{phase, run_id, family, condition, round, phase_started_at, phase_ends_at, done, total, eta_s, placement, profile, wan_state, updated_at}
```

| Key | Content |
|---|---|
| `phase` | `idle` or a phase of "Life of a run" |
| `run_id`, `family` | Run id, experiment name. Null when idle |
| `condition` | `arch`, `profile`, `devices`, `outage_s`, `store_forward`. Null when idle |
| `round` | Repetition, from 1. Null when idle |
| `phase_started_at` | Epoch seconds |
| `phase_ends_at` | Planned end for `warmup`, `measure`, `outage`, `recovery`, `drain`, otherwise null |
| `done`, `total` | Finished runs of the matrix (`interrupted` not counted), runs in the matrix |
| `eta_s` | Estimate for this start, from the matrix durations. Null when idle |
| `placement` | Same as `arch`. Null when idle |
| `profile` | Netem profile last applied, null if none yet |
| `wan_state` | `up` or `down`, as commanded by the orchestrator, null if not known yet |
| `updated_at` | Time of this write. `live.json` has it too. An old value in a non-idle phase means a killed orchestrator |

`idle` is written before work starts, at the campaign end and on a stop, after the testbed reset. Between runs of a campaign the phase is never `idle`, so the panel stays off the brokers.

### state/live.json

Written every 5 s while the capture runs. Empty `windows` and null `run_id` when idle.

```
{run_id, updated_at, windows: [{t, n_results, n_expected, p50_ms, p95_ms, queue_len, decision_cpu}]}
```

At most 90 windows of 10 s, the last 15 minutes, oldest first, including the open one and windows without results.

| Key | Content |
|---|---|
| `t` | Window start, epoch seconds, a multiple of 10 |
| `n_results` | Unique `agri/results/+` records of this run by arrival time at the orchestrator, from the existing capture |
| `p50_ms`, `p95_ms` | `t_actuator - t_sensor` of those records, linear interpolation. Null without records |
| `n_expected` | Increase of `decision_commands_total` over the window, summed over the active decision services. A result exists only per command, not per reading, so readings would be the wrong base. Taken as the difference of two instant queries, because `increase` over 10 s has too few samples at a 10 s scrape |
| `queue_len` | `sum(sf_queue_length)` of the active gateways and decision services at the window end |
| `decision_cpu` | CPU cores of the active decision containers, cAdvisor, 60 s rate, at the window end |

The three Prometheus values are null in the open window, when no series exists, and when Prometheus fails. A failure never stops the run or the file writes, and a later write tries again. With a 10 s scrape, `n_expected` can differ from `n_results` by one window.

### agri_orchestrator.prom

Written atomically to `textfile_dir` at every phase change and every live write. The Monitoring VM node_exporter exports it, with label `vm="monitoring"`.

```
agri_run_phase{phase="measure"} 1
agri_run_results_total 123
```

`agri_run_phase` exists only for the current phase. `agri_run_results_total` is a counter of unique results since the orchestrator started. `infra/template/prepare.sh` makes this folder writable only by root, so the operator must grant the orchestrator user write access, or the file is missing and only a warning appears.

## Run data layout

All paths are below `<data_dir>/<matrix name>/`. Timestamps are epoch seconds, UTC. CSV files use `,`, LF, a header row, UTF-8. Empty cells are empty strings. Analysis takes runs from `index.csv` or `*/meta.json`, ignores `_attempts/`, and uses only `status` `ok` for statistics.

```
<matrix name>/
  campaign.json
  state.json
  index.csv
  _attempts/<run_id>.<n>/
  <run_id>/
    meta.json
    results.csv
    anomaly.csv
    readings.csv          outage runs only
    outage.csv            outage runs only
    labels.csv            or partial-labels.csv
    router_counters.csv
    resources.csv
    service_metrics.csv
    sync.csv
    mqtt_fog.jsonl.gz
    mqtt_cloud.jsonl.gz
```

`failed` and `interrupted` runs hold what existed when they ended: always `meta.json`, possibly `outage.csv`, and uncompressed `mqtt_<broker>.jsonl`.

### campaign.json

`format` (1), `matrix`, `matrix_sha256`, `seed`, `edges` (list), `plan` (run ids in order).

### state.json

Used by the orchestrator only. `format`, `matrix`, `matrix_sha`, `seed`, `created`, `resumed`, `plan`, `runs`. Each entry of `runs`: `attempts`, `started`, `finished`, `status` (`running` or a run status), `phase`, `phase_since`, `error`.

### index.csv

One row per run that ended, the latest attempt.

```
run_id,experiment,rep,seed,arch,profile,devices,interval_s,outage_s,store_forward,status,window_start,window_end,results,gaps,warnings
```

`store_forward` is `true` or `false`. `outage_s` is 0 without an outage. `results` is the row count of `results.csv`. `gaps` and `warnings` are counts.

### _attempts

The folder of an earlier attempt, moved when the run starts again. `<n>` is the attempt number.

### meta.json

| Key | Type | Content |
|---|---|---|
| `format` | int | 1 |
| `run_id` | string | |
| `status` | string | Run status |
| `error` | string or null | Reason for `failed`, `interrupted`, `invalid` |
| `traceback` | string | Only for `failed` by an unexpected error |
| `seed` | int | `SEED` of the fleet |
| `attempt` | int | From 1 |
| `plan_index` | int | Position among the runs of this start, from 1 |
| `matrix` | object | `name`, `sha256`, `seed` |
| `condition` | object | `experiment`, `rep`, `arch`, `profile`, `devices`, `interval_s`, `outage_s`, `store_forward`, `sync`, `anomaly_mode`, `anomaly_rate`, `time_scale`, `outage_mode` (null without an outage) |
| `timing` | object | The timing keys above, in seconds |
| `edges` | list | Edge VM names |
| `devices_per_edge` | object | VM name to device count |
| `phases` | object | Phase name to the time it began, plus `finished`, in order |
| `window` | object or null | `start`, `end`, `seconds`. Measurement window on the Monitoring clock. Null if not reached |
| `outage` | object or null | `requested_s`, `mode`, `down_ts`, `up_ts`, `duration_s`, `exit_code`, `source` (`outage.sh stdout`) |
| `store_forward_check` | object or null | `expected`, `checked_at`, `verified`, `ok`, `mismatch`, `problems`, `services`. Each service: `vm`, `service`, `observed_info`, `observed_placement`, `observed_store_enabled`, `expected_info`, `expected_store_enabled`, `verifiable`, `ok` |
| `sync_settings` | list | Effective upstream sync setting of every expected `decision` and `gateway`, from `sync_info` at the window start (window end if nothing is readable then): `vm`, `service`, `participant` (the decision services and the Fog gateway take part in sync), `verifiable`, `role` (`producer`, `forwarder` or empty), `upstream_sync` (`on`, `off`, or null when the service has no series), `summary_s` (`SYNC_SUMMARY_S` of a producer, `-` for the forwarder) |
| `sync_check` | object or null | `expected` (`on` or `off`), `status`, `arrivals`, `arrivals_in_window`, `segments` (`start`, `end`, `arrivals`: the window without the outage, from `down_ts` to `up_ts`), `settings`, `problems`, `warnings`. With `sync`: `fail` when a segment has no sync arrival at the Cloud broker or a participant runs with `UPSTREAM_SYNC` off; `fail` makes the run `invalid`. `not_applicable` in the `cloud` placement. Without `sync`: `warning` when sync messages arrive or a service has it on, also copied to `warnings` |
| `anomaly_mode_check` | object or null | `expected` (`thread` or `process`), `status` (`pass`, `fail`, `unverified`), `settings` (each expected decision service: `vm`, `service`, `verifiable`, `anomaly_mode`, from `decision_anomaly_mode` and `decision_info` at the window start, window end if nothing is readable then; no `decision_anomaly_mode` series means `thread`), `problems`. `fail` when a decision service runs another mode, or with `process` when a decision service cannot be read; `fail` makes the run `invalid`. With `thread` an unreadable service gives `unverified` and no failure |
| `profile_check` | object | `status` (`pass`, `fail`, `skipped`), `detail`, `exits` (device to `delay_ms`, `jitter_ms`, `distribution`, `loss_pct`, `rate_kbit`, `limit`, `handle`, `record`). `skipped` means the run ended before the check. `fail` makes the run `failed` before the measurement |
| `panel_check` | object or null | `status` (`skipped`, `clear`, `connected`, `unreachable`), `url`, `checked_at`, `attempts`, `brokers` (panel answer), `detail` |
| `expected_containers` | list | `<vm>/<service>` from `placement.tsv`, without hub rows |
| `missing_containers` | list | `<vm>/<service>/<cpu_cores or memory_bytes>` |
| `unexpected_containers` | list | `<vm>/<service>` seen but not expected, from the cAdvisor series of the window. Only containers with a CPU sample inside the window count (`timestamp(container_cpu_usage_seconds_total)` at or after the window start), so a container of the previous placement that Prometheus still returns from its last samples is ignored. Warning only, the status does not change |
| `infra_check` | object | Infrastructure containers after `reset`, before `services`: `status` (`pass`, `fail`, `skipped`), `containers` (VM to service to `state` and `status` from `docker ps -a`), `problems`. `fail` makes the run `failed` |
| `session_purge` | object | Broker sessions before `services`: `status` (`pass`, `fail`, `unverified`, `skipped` in a dry run or when the run ended earlier), `purge` (`protocol`, `clean_session`, `client_ids`, per broker `address`, `purged`, `failed`), `queues` (`fresh_after`, per broker `scraped_at`, `stored`, `retained`, `disconnected`, `queued`; `problems`, `unverified`, `warnings`), `problems`. `fail` makes the run `failed` |
| `placement_check` | object | Running containers after the `services` phase, before the measurement: `status` (`pass`, `fail`, `skipped` in a dry run or when the run ended earlier), `running` (VM to service names from `docker ps`), `unexpected` (`<vm>/<service>`), `problems` (unreadable `docker ps`). `fail` makes the run `failed` |
| `gaps` | list | `{"kind", "detail"}` |
| `warnings` | list | Text |
| `brokers` | object | `fog`, `cloud`, each `address`, `tls`, `user`, `ever_connected`, `connected_at_stop`, `disconnects`, `messages` |
| `messages` | object or null | `primary_broker`, `results`, `anomaly`, `readings` (null without an outage), each `rows`, `duplicates`, `per_broker`; `rejected` (reason to count), `foreign_run`, `wrong_arch`; `sync` with `rows`, `duplicates` (repeats by `sync_id`), `invalid`, `events`, `summaries` |
| `labels` | object or null | `file`, `rows`, `missing_edges`, `edges`. Each edge: `found`, `rows`, `stale_rows` |
| `clock_offset` | object | `reference` (`monitoring`), `threshold_ms`, `max_abs_offset_ms` (largest `\|offset_ms\|`, against Monitoring). `start`, `end`: VM to null or `basis` (`reference` for Monitoring, `sourcestats` otherwise), `offset_ms` (sourcestats `Offset` of 10.20.0.10; null when it is missing), `std_dev_ms`, `last_sample_ms` (raw last sample of `sources`, information only), `system_offset_ms` (tracking `System time`), `reference_id`, `reference`, `stratum`, `leap`, `last_offset_ms`, `rms_offset_ms`, `max_error_ms`, `ok`. Monitoring adds `local_reference`; the others add `tracks_reference`, `source` (`state`, `stratum`, `reach`, `offset_ms`, `error_ms`) and `sourcestats` (`samples`, `span_s`, `offset_ms`, `std_dev_ms`) |
| `clock_window` | object | Clock check over the measurement window: `status` (`pass`, `fail`, `incomplete`, `skipped`), `threshold_ms`, `reference` (Monitoring address), `path` (VMs whose clocks stamp the run's times), `vms` (VM to `on_path`, `basis` (`tracking.log`, or `chronyc tracking` for Monitoring), from `tracking.log`: `updates`, `references`, `max_abs_offset_ms`, `max_offset_sd_ms`, `over_threshold_from`, `over_threshold_to`; for Monitoring `tracking` with `start` and `end` (`reference_id`, `reference`, `stratum`, `leap`); from Prometheus: `sync_status_min`, and as information `timex_max_abs_offset_ms`, `timex_max_estimated_error_ms`), `problems`, `missing`, and as information `reference_jump_suspected` (bool), `vm_jump_suspected` (VM or null). `fail` makes the run `invalid` |
| `versions` | object | `orchestrator` (`package`, `commit`, `date`), `vms` (VM to `commit`, `date`), `router_scripts` (`sha256sum` lines for every file `setup-router.sh` installs under `paths.router_dir`: the five scripts, `lib/common.sh`, `profiles.conf`, `router.conf`), `images` (VM to `<name> <image>` lines) |
| `router_wan` | object | `wan-a`, `wan-b`, each `tx_bytes`, `rx_bytes`: end minus start of the window |
| `counters` | object | The `final` rows of `service_metrics.csv` (last sample since the window start), summed over VMs: `decision_anomaly_dropped_total`, `decision_ack_timeouts_total`, `sf_lost_messages_total`, `sf_dropped_messages_total`, `vs_messages_published_total` |

A run with dropped scoring stays `ok`. M6 must report `counters.decision_anomaly_dropped_total`, because the anomaly metrics of that run cover fewer readings.

### results.csv

One row per `msg_id`, validated against the `results` schema. Topics `agri/results/+` from both brokers, primary broker first (`cloud` for `arch=cloud`, otherwise `fog`), then earliest arrival. Messages of another run or another `arch` are counted, not written.

```
run_id,msg_id,arch,profile,devices,t_sensor,t_decision,t_actuator,latency_ms,decision_ms,broker,rx_ts
```

`latency_ms` is `t_actuator - t_sensor`, `decision_ms` is `t_decision - t_sensor`. `rx_ts` is the arrival at the orchestrator, on the Monitoring clock. Includes records after the window, such as a drained backlog. Filter on `t_sensor` and `window` for window statistics.

### anomaly.csv

One row per `(device_id, msg_id)`, same rules, `agri/anomaly/+`.

```
run_id,msg_id,device_id,ts,score,is_anomaly,broker,rx_ts
```

`is_anomaly` is `True` or `False`.

### readings.csv

Outage runs only. One row per `(device_id, msg_id)` from `agri/sensors/+`. The rows with `broker` equal to the primary broker tell which readings reached the decision side, and `rx_ts` when.

```
run_id,msg_id,device_id,ts,broker,rx_ts
```

### outage.csv

Outage runs that reached the outage phase. One row.

```
run_id,requested_s,mode,down_ts,up_ts,duration_s,exit_code
```

`down_ts` and `up_ts` are the times printed by `outage.sh`, on the Router clock, empty if not printed. `duration_s` is their difference.

### labels.csv and partial-labels.csv

Exactly one of the two exists in a run that reached `collect`. `labels.csv` when every Edge VM answered. `partial-labels.csv` when an Edge VM gave no valid file, with the rows of the others. Do not use a partial file as complete ground truth. Sorted by `ts`. Rows of another `run_id` are dropped.

```
run_id,device_id,ts,seq,kind,field,episode
```

`kind` is `spike`, `stuck` or `drift`. `field` is a message field. Join to `anomaly.csv` with `msg_id` = `<run_id>.<device_id>.<seq>`. A reading without a row is not anomalous. A header alone is a valid file.

### router_counters.csv

Two phases, four rows each when readable, at `start` and `end` of the window.

```
run_id,phase,ts,iface,tx_bytes,rx_bytes
```

`iface` is `wan-a` or `wan-b`. Bytes as read from `traffic-counters.sh show`, IP layer, tx counted before netem. Use differences.

### resources.csv

Long format, range queries over the window with step `prometheus.step_s`.

```
run_id,series,vm,service,ts,value
```

| `series` | `service` | Value | Query |
|---|---|---|---|
| `container_cpu_cores` | Compose service | CPU cores | `rate(container_cpu_usage_seconds_total[60s])` |
| `container_memory_bytes` | Compose service | Bytes | `container_memory_working_set_bytes` |
| `overhead_cadvisor_cpu_cores` | `cadvisor` | CPU cores | Same |
| `overhead_cadvisor_memory_bytes` | `cadvisor` | Bytes | Same |
| `overhead_mosquitto_exporter_cpu_cores` | `mosquitto-exporter` | CPU cores | Same |
| `overhead_mosquitto_exporter_memory_bytes` | `mosquitto-exporter` | Bytes | Same |
| `vm_cpu_pct` | empty | Percent of all CPUs of the VM | `node_cpu_seconds_total`, idle, 60 s rate |
| `vm_memory_used_bytes` | empty | Bytes | Total minus available |
| `vm_net_rx_bytes_per_s` | empty | Bytes per second | Physical interfaces, 60 s rate |
| `vm_net_tx_bytes_per_s` | empty | Bytes per second | Physical interfaces, 60 s rate |

`vm` is the Prometheus label: `cloud`, `fog`, `edge<k>`, and for the `vm_` series also `router`, `monitoring`, `access`. The tools of the metrics profile appear only on `overhead_` rows. Every container series that Prometheus returns for the window is written, including one of the previous placement that still appears from its last samples for a few minutes after it was removed. `unexpected_containers` counts only containers with a CPU sample inside the window. Without any such sample series every container counts. Prometheus keeps only `container_cpu_usage_seconds_total` and `container_memory_working_set_bytes` of cAdvisor (`monitor/prometheus/prometheus.yml`), so `container_last_seen` is not available. With a warm-up below 60 s, the first points of a CPU series use a shorter range than 60 s, as in the pilot; the full matrix warms up for 60 s.

### service_metrics.csv

Instant queries at three moments: `start` and `end` of the window, `final` at the end of `drain`. At `start` and `end` the query is the plain series. At `final` it is `last_over_time(<series>[<s>s])` with `<s>` = final minus window start, rounded up, plus 60, so each series gives its last sample since the window start. The `vsensors` containers stop in `fleet_stop`, before `final`, and Prometheus marks their series stale; a plain query at `final` returns nothing for them. `ts` is the query moment, not the time of that sample. Long format, one row per series.

```
run_id,phase,ts,job,vm,metric,labels,value
```

`job` is `decision`, `gateway` or `vsensors`. `labels` is `key=value` pairs joined by `,`, sorted, for example `kind=sensors,result=accepted`, without `job`, `vm`, `instance`, `role`. Parse this column with the CSV reader, since it is quoted when it has commas.

Metrics: `decision_anomaly_dropped_total`, `decision_ack_timeouts_total`, `decision_messages_total`, `decision_commands_total`, `decision_results_total`, `decision_outputs_total`, `decision_anomalies_total`, `decision_inference_seconds_sum`, `decision_inference_seconds_count`, `gw_received_messages_total`, `gw_routed_messages_total`, `gw_invalid_messages_total`, `sf_queue_length`, `sf_lost_messages_total`, `sf_dropped_messages_total`, `sf_drain_seconds`, `sf_drains_total`, `vs_messages_published_total`, `vs_publish_errors_total`, `vs_skipped_ticks_total`, and for upstream sync `sync_produced_messages_total`, `sync_handoff_messages_total`, `sync_received_messages_total`, `sync_forwarded_messages_total`, `sync_deduplicated_messages_total`, `sync_queue_length`, `sync_lost_messages_total`, `sync_dropped_messages_total`, `sync_drained_messages_total`, `sync_drain_seconds`, `sync_drains_total`. The `sync_*` series exist only in runs with sync on.

Services restart in every run, so counters start near 0 when the fleet starts. A counter at `final` is the total since the service started: for `decision` and `gateway`, which run until `teardown`, the value at the end of `drain`; for `vsensors`, the last scrape before its container stopped, so up to one scrape interval (10 s) of the last messages can be missing; `end` minus `start` is the count inside the window. `sf_drain_seconds` is a gauge and holds the last completed drain, so read it at `final`. A store-and-forward-off run counts its losses in `sf_lost_messages_total` of each service.

### sync.csv

One row per `sync_id` that reached the Cloud broker, in arrival order, written in every run (header only without sync). Repeats are counted in `messages.sync.duplicates`, messages that fail the check in `messages.sync.invalid`.

```
run_id,msg_id,kind,event,device_id,ts,window_start,window_end,payload_bytes,rx_ts
```

`msg_id` is the `sync_id`. `kind` is `event` or `summary`; `event` is `result` or `anomaly` for events, empty for summaries. `ts` is `t_actuator` of a result event or `ts` of an anomaly event, empty for summaries; `window_start` and `window_end` are set for summaries only. `payload_bytes` is the payload size as received. `rx_ts` is the arrival at the orchestrator.

### mqtt_fog.jsonl.gz and mqtt_cloud.jsonl.gz

Everything received from that broker, one JSON object per line: `rx_ts`, `topic`, `payload` (the message as a string, unparsed). Topics: `agri/results/+`, `agri/actuator/+`, `agri/anomaly/+`, `agri/status/+`, and `agri/sensors/+` in outage runs; on the Cloud broker also `sync/event/+` and `sync/summary/+`. Latency runs do not capture readings, to keep the disk usage low; use `vs_messages_published_total` and `decision_messages_total` there. Compare `agri/status/router` to `outage.csv` only as a check.

## Upstream sync campaign

`matrices/sync.yml` runs after `full.yml` has finished, with a checkout of this branch on every VM and images built from it. It is its own campaign: its own `state.json`, `campaign.json` and folder `<data_dir>/sync/`, so it never touches the `full` campaign or its state file.

1. Let `full.yml` finish. Do not change the checkout during a campaign: the state file checks the matrix sha256, and the VMs must run the code the campaign started with.
2. Update the checkout on Monitoring, Fog, Cloud and every Edge VM, and rebuild the images: `bash infra/compose/compose.sh --vm <role> build` on each VM.
3. Rebuild the ACL files of the Fog and the Cloud broker, so `decision` and `gateway` on Fog and `gateway` and `monitor` on Cloud get the `sync/` grants: every `broker/add-user.sh` call rewrites the whole `acl` file of its tier from `broker/roles/`, so one call per tier for an existing user with its current password is enough (`broker/README.md`). Then restart both brokers.
4. `python run.py matrices/sync.yml --dry-run` shows 90 runs and the estimate, 23 h 49 min 30 s.
5. `python run.py matrices/sync.yml`.

Compare each sync run with its twin in `full`: the twin's run id is the sync run id without `-sy1`. `router_wan` and `router_counters.csv` hold the sync traffic on wan-a and wan-b, `sync.csv` what reached the cloud, and `service_metrics.csv` the `sync_*` counters.

## Anomaly process campaign

`matrices/procml.yml` measures the decision service with Isolation Forest scoring in a child process (`ANOMALY_MODE=process`, `services/decision/README.md`) against a `thread` control. It is its own campaign with its own state file and folder `<data_dir>/procml/`, run when no other campaign is running.

1. Update the checkout on Monitoring, Fog, Cloud and every Edge VM.
2. Rebuild only the decision image: `bash infra/compose/compose.sh --vm edge build decision` on every Edge VM, `--vm fog build decision` on Fog, `--vm cloud build decision` on Cloud. No other image changes and the broker ACLs stay as they are.
3. `python run.py matrices/procml.yml --dry-run` shows 36 runs and the estimate, 8 h 3 min.
4. `python run.py matrices/procml.yml`.

A process run and its control share the run id except for `-ap1`. `anomaly_mode_check` in `meta.json` shows the mode each decision service ran.

## Field target

Independent of the virtual campaign: own matrices, own environment file, own data folders. `run.py` sees `target: field` in the matrix and switches to the field target, so the command is the same.

```
python run.py matrices/field-f1.yml --dry-run
python run.py matrices/field-f1.yml
python run.py matrices/field-f2.yml --only f2-fog-tls0-node-o120-k00
python run.py matrices/field-f2.yml --yes --operator-last --limit 27
```

| Field option | Meaning |
|---|---|
| `--config-channel mqtt` | Default. Mode, TLS and the stimulus go to the nodes through `field/node-config.sh` before every run; no reflash |
| `--config-channel flash` | Old path with the fixed builds: a reflash prompt whenever mode or TLS changes, no stimulus |
| `--operator-last` | Runs that need the operator (F2 `node`, the N2 power cut) after all others, each group in plan order. The state file keeps the plan of the matrix, so the option can be added or left out between invocations |
| `--hub-label NAME` | Which machine is the hub, over `hub_label` of the environment file. A matrix with `hub_label` refuses another label |
| `--block-size N` | One battery block of whole repetitions: N must be a multiple of the runs of one repetition (3 for `field-laptop-energy`, one per architecture) and split the repetitions evenly, otherwise exit 2. The block runs, then the message to charge the hub battery; the same command goes on with the next block. `meta.json` records `block_index` |
| `--idle-per-block` | With `--block-size`: after the battery gate, 5 min `hub-idle` with the containers stopped at the start of the block, written to `_idle/<hub_label>/` with `block_index`; with the battery gate on, an idle whose battery status was not only `Discharging` gets `valid: false` and `invalid_reason`, and the analysis leaves it out; off by default |

`python run.py hub-idle --minutes 10 [--hub-label laptop] [--dry-run]` stops the hub stack, records the hub power for the given time with `field/hub-power.py`, and writes `<data_dir>/_idle/<hub_label>/<UTC time>/idle.json` and `hub_power.csv`. The analysis subtracts it from the run power.

It runs **on the Monitoring VM**, from a checkout, with `cp env-field-mikrotik.example.yml env-field.yml` for the campaign (`env-field.example.yml` is the hostapd fallback). Monitoring reaches the hub over SSH at its VPN address `field_hub.vpn_ip`, through the tunnel; Monitoring opens the connection, and the access VM forwards 22/tcp for it. Hub commands run over SSH, Cloud commands over mgmt-net, and Monitoring commands such as the state file run locally. The hub cannot open a connection back, except UDP 123 to Monitoring, so nothing here depends on one. The hub broker is captured at `10.30.0.2:1883`, the monitor listener, with the read-only `monitor` user and client id `orchestrator-hub`. The capture and SSH cross the tunnel, so they count in `mgmt_bytes` and never as data leaving the field.

| Key of `env-field.yml` | Default | Meaning |
|---|---|---|
| `field_ap` | `hostapd` | `mikrotik`, `external` or `hostapd`, see `field/README.md`, section "field_ap". With `hostapd` every dry run and every command is the same as before this key existed |
| `field_if` | required with `mikrotik` and `external` | The one Ethernet port of the hub |
| `node_macs`, `node_ips` | required with `mikrotik` and `external` | `n1` and `n2`. The single source of the node addresses: `render_rsc.py` writes the MikroTik static leases from them, the orchestrator passes the addresses to `wan-counter.sh` and `fault.sh --verify`, compares them with the MikroTik leases before the first run, and refuses an address outside the field network, inside the DHCP pool, on the hub or the gateway, or other than the inventory |
| `wifi_if` | required with `hostapd` | Wi-Fi interface for the byte counters, the transmit power and the station list |
| `hub_label` | `desktop` | The machine that is the hub. With `mikrotik`, `external` or a given label the data goes to `<data_dir>/<matrix>/<hub_label>/` |
| `hub_power` | `auto`: on with `mikrotik` and `external` | `field/hub-power.py` during every run, `meta.json` `hub_power` and `hub_power.csv` |
| `battery_gate`, `battery_min_pct` | `auto` (on with `hub_label: laptop`), 40 | A run starts only when the hub battery is `Discharging` and at or above the limit; otherwise the operator is asked, through the operator wait of the panel |
| `cpu_governor` | `auto`: on with `mikrotik` and `external` | `performance` during a run, the previous governor back at teardown |
| `hub_profile` | `full` | `constrained` limits the Fog containers, see `field/README.md`, section "switch-mode.sh" |
| `weak_method` | `txpower` | How `f1_weak` weakens Wi-Fi: `txpower` lowers the hub power, the weak runs sit between the normal runs; `physical` leaves the power alone, the weak runs come last as one block between two operator prompts. `--list` reads it too |
| `weak_txpower_mbm` | 500 | Hub transmit power of a weak run in mBm, 100 to 3000 in steps of 100 |
| `weak_rssi_dbm` | `[-85, -72]` | Target band of the N1 RSSI at the end of the warmup of a weak run. Outside it the run gets the warning `rssi_out_of_band` and still counts. Calibrate it in the pilot |
| `panel_internal_url` | empty, check skipped | Asked with `curl` on Monitoring |
| `paths.repo_dir` | `~/agri-iot-v2` | Checkout on Cloud |
| `paths.monitoring_state_dir` | `~/agri-iot-v2/experiments/state` | Where the panel reads `current.json` |
| `brokers.hub` | `orchestrator` | 127.0.0.1:1883 |
| `brokers.cloud` | `orchestrator` | 10.20.0.11:8883 with TLS, from Monitoring over mgmt-net, so the capture crosses neither the WAN of the hub nor its tunnel |
| `ssh`, `inventory`, `data_dir` | As above | |

| Matrix | Runs | Conditions | Estimated |
|---|---|---|---|
| `field-f1.yml` | 27 | `f1`: architecture × TLS, 18 runs; `f1_weak`: architecture, TLS off, weak Wi-Fi, 9 runs | 10 h 57 min |
| `field-f2.yml` | 36 | 9 at 2 min, wan × architecture at 10 min | 12 h 12 min |
| `field-laptop-energy.yml` | 9 | architecture, TLS off, normal Wi-Fi; `hub_label: laptop`, needs `--hub-label laptop` | 3 h 39 min |

F2 runs with TLS off. The specification does not name a level, and this is a choice to review. Run id: `<experiment>-<arch>-tls<0|1>[-<fault>-o<fault_s>][-w<wifi>]-k<rep>`, `-wweak` only for weak runs. The factor `wifi` is `normal` or `weak`, `normal` when absent, and a weak run takes no fault. The normal runs keep the ids, seeds and order they had before `f1_weak`: they are shuffled alone, as before, and the weak runs are put into each round at seeded places (`txpower`) or after all of them (`physical`). A resumed campaign runs its pending runs in the order of the current method. The estimate includes 420 s per run for setup; the 30 s for the node configuration fall inside it, so the numbers above did not change.

Operator prompts with `--config-channel mqtt`: none in F1 with `weak_method: txpower`, two with `physical` (move N1 before the weak block, move it back after it; the state file remembers the position across restarts), and two per F2 `node` run (cut N2, restore N2), 18 in all, plus the start question unless `--yes`. Day plan:

| Day | Command | Runs | Estimated | Operator |
|---|---|---|---|---|
| 1 | `python run.py matrices/field-f1.yml --yes` | 27 | 10 h 57 min | No with `txpower`. With `physical`: `--limit 18` unattended, then the 9 weak runs at the desk, 3 h 39 min |
| 2 | `python run.py matrices/field-f2.yml --yes --operator-last --limit 27` | 27 (wan and hub) | 9 h 27 min | No |
| 3 | `python run.py matrices/field-f2.yml --yes --operator-last` | the 9 `node` runs left | 2 h 45 min | Yes |

Day 2 started at 22:00 without `--limit` reaches the `node` runs at about 07:30.

### Life of a field run

`agri_exp.field_orchestrator.FIELD_PHASES`: `versions`, `firmware`, `reset`, `services`, `capture`, `warmup`, `measure`, `outage`, `recovery`, `drain`, `capture_stop`, `teardown`, `collect`. `outage` is the fault, named so the panel shades it.

Before a run with `field_ap: mikrotik` or `external` the orchestrator checks the access point (`ap-mikrotik.sh ready`, or the address on `field_if`); when it is not ready the run does not start and the campaign stops, so the run stays pending. The first run of a campaign also compares the MikroTik static leases with `node_macs` and `node_ips`. With the battery gate on, the hub battery comes next. `versions` sets the CPU governor; `capture` starts `hub-power.py record`, `capture_stop` stops it and copies its samples; `teardown` puts the governor back.

| Phase | Action |
|---|---|
| `firmware` | Flash channel only: when mode or TLS differs from the last flash, the operator gets the `pio` commands and presses Enter. The state file remembers the last flash |
| `reset`, `services` | `field/switch-mode.sh` on the hub and `switch-placement.sh --vm cloud` on Cloud, with `DEVICE_FILTER=n1` for both decision services. Weak run with `txpower`: `sudo -n iw dev <wifi_if> set txpower fixed <weak_txpower_mbm>`, then `iw dev <wifi_if> info` must show that value in dBm, or the run ends `invalid` with the gap `wifi_txpower` before the capture |
| `capture` | Starts the capture. Mqtt channel: `field/node-config.sh` for N1 with the stimulus and for N2 without it, then 30 s for the restart. The stimulus epoch is the planned window start in F1, and 15 s before the planned fault in F2 |
| `warmup` | Asks the panel before it ends, see `docs/monitoring.md`. Mqtt channel: the last heartbeat of each node must carry the published `cfg`, the run `arch` and `tls`, or the run ends `invalid` before the window. Then it waits for the planned window start |
| `measure` | F1: `wan-counter.sh start`, Wi-Fi counters, `sudo -n iw dev <wifi_if> station dump` at the start and end of the window, `measure_s`. A weak `txpower` run reads `iw dev <wifi_if> info` again at the end; another value, for example after a hostapd restart, makes it `invalid`. F2: waits `outage_at_s`; no counters |
| `outage`, `recovery` | F2: `sudo -n field/fault.sh <fault> <s>`. For `node` the operator cuts N2 at the prompt and restores it at the next one. Then `recovery_s` |

`teardown` puts the transmit power back with `set txpower auto` and checks `iw dev <wifi_if> info`; so do a stop, an error and Ctrl-C, and the start of a campaign that has weak `txpower` runs. When the power does not leave the weak value the campaign stops, because the next normal run would be weak too. `warmup` also keeps the N1 heartbeat RSSI of every F1 run, and checks the band of a weak run.

`meta.json` keys of the hub: `hub_label`, `hub_profile`, `hub_power` (`sources`, `absent` with the reason per missing source, `samples`, `mean_w`, `total_j`, `preferred`, `battery_start_pct`, `battery_end_pct`, `missing_ratio`, and per source `battery_mean_w`, `rapl_mean_w`), `battery_gate` (the state the run started with), `cpu_governor` (`requested`, `previous`, `applied`, `reason`, `restored`), `wifi_bytes_source` (`iface` or `nft`), `link_outages` (per node `link_lost`, `down_total_s`, `down_max_s`, `open`), `fault.verify` (WAN fault on one NIC: `down`, `up`, `ok`, `detail`). `firmware_check` also holds `n1_wifi_ps` and `n2_wifi_ps` from the first heartbeat.

`meta.json` key `wifi_link`: `wifi`, `method`, `block`, `position_prompt`, `txpower` (`requested_mbm`, `set_exit`, `start_dbm`, `end_dbm`, `ok`, `detail`, `restored`, `restored_dbm`), `band_dbm`, `warmup_rssi_dbm`, `warmup_heartbeats`, `stations` (`start` and `end`, per node `signal_dbm`, `signal_avg_dbm`, `tx_retries`, `tx_failed`, `tx_packets`, `rx_packets` with hostapd; `signal_dbm`, `tx_rate_mbps`, `rx_rate_mbps`, `uptime_s`, `source: mikrotik` with the MikroTik; `{"status": "unreachable", "detail": ...}` when the MikroTik did not answer; `null` with `external`, where `uplink_measured` is `false`. The MAC comes from the `dhcp-host` lines of `/etc/dnsmasq.d/agri-field.conf` with hostapd and from `node_macs` otherwise), `window` (per node mean `rssi_dbm` of the heartbeats, `heartbeats`, `link_lost` events in the window). `index.csv` has a `wifi` column.

Status: `invalid` when the transmit power of a weak run is refused or not shown by `iw dev <wifi_if> info` at the start or end of the window (`wifi_txpower`), when the firmware reports another mode or TLS, a heartbeat in the window carries another `cfg`, `arch` or `tls`, an N1 reading in the window has no stimulus, the panel holds a connection or cannot be asked. `incomplete` with a gap: `broker` (hub always, Cloud only in `cloud`), `node_missing`, `config_heartbeat`, `wan_counter`, `wifi_counters`, `station_dump` (N1 missing from the station list, or the command failed; N2 missing is a warning), `clock_offset`, `fault_times`. Exit 4 from `fault.sh` stops the campaign. `firmware_check` covers N1 mode and TLS from `agri/power/n1`, and N2 mode from `agri/sensors/n2`. N2 TLS cannot be seen.

### Field run data layout

The format is the one in `analysis/README.md`, section "Field input format". All paths are below `<data_dir>`, on Monitoring, where the panel reads them too.

```
field-f1/  campaign.json state.json index.csv _attempts/
  <run_id>/  meta.json power.csv results.csv traffic.csv readings.csv mqtt_hub.jsonl.gz mqtt_cloud.jsonl.gz
field-f2/  campaign.json state.json index.csv _attempts/
  <run_id>/  meta.json fault.csv actuator.csv events.csv readings.csv mqtt_hub.jsonl.gz mqtt_cloud.jsonl.gz
```

With `field_ap: mikrotik` or `external`, or a given `hub_label`, every matrix folder has one more level, `field-f1/desktop/`, `field-laptop-energy/laptop/`, and each run folder also holds `hub_power.csv` (`ts,battery_w,battery_status,battery_pct,rapl_j,rapl_w,missing`). The idle measurements are in `_idle/<hub_label>/<UTC time>/`.

| File | Columns | Source |
|---|---|---|
| `power.csv` | `run_id,msg_id,device_id,ts,arch,tls,current_ma,voltage_v,power_mw,rx_ts` | `agri/power/+`. `tls` is `true` or `false` |
| `results.csv` | `run_id,msg_id,arch,profile,devices,t_sensor,t_decision,t_actuator,latency_ms,decision_ms,broker,rx_ts` | See below. `profile` is `clear`, `devices` is 1, the decision service sees only N1 |
| `traffic.csv` | `run_id,ts_start,ts_end,wan_tx_bytes,wan_rx_bytes,wan_messages,mgmt_bytes,wifi_tx_bytes,wifi_rx_bytes` | One row. From `wan-counter.sh`: `cloud_tx_bytes`, `cloud_rx_bytes`, `messages`, `mgmt_bytes`. Wi-Fi with hostapd: end minus start of the `/sys/class/net` counters, hub view. Wi-Fi on one NIC: `node_tx_bytes` and `node_rx_bytes` of `wan-counter.sh`, IP layer only, lower than interface counters. `wan_messages` can be empty |
| `readings.csv` | `run_id,msg_id,device_id,ts,soil_moisture,soil_moisture_30,soil_temp_c,temp_c,humidity,pressure_hpa,lux,rain,sensor_faults,stimulus,probe_moisture,probe_raw,probe_raw_30,rx_ts` | `agri/sensors/+`, values as received. With the stimulus `soil_moisture` is the value fed to the rule and `probe_*` the probe |
| `fault.csv` | `run_id,fault,target,requested_s,start_ts,end_ts,exit_code` | One row, times from `fault.sh` stdout, hub clock. `target` is `n2` for `node`, otherwise `hub` |
| `actuator.csv` | `run_id,msg_id,device_id,ts,action,reason,rx_ts` | `agri/actuator/+`. Endings `.link_lost`, `.max_run`, `.no_flow` are safety events |
| `events.csv` | `run_id,ts,node,event,target` | See below |

Rows are unique per message, sorted by time, and include everything captured, so filter on `window`. `sensor_faults` holds the failed fields of a reading, separated by `;`, and is empty when nothing failed. `readings.csv` always has all its columns. A field the node did not send is an empty cell: N1 has no `temp_c` or `humidity`, N2 no `soil_moisture`.

**Latency join.** Edge mode publishes no `agri/results`. The firmware reuses the reading `msg_id` on the actuator message, so `results.csv` in `edge` joins `agri/sensors/n1` and `agri/actuator/n1` on `msg_id`: `t_sensor` is the reading `ts`, `t_actuator` the actuator `ts`, `decision_ms` the actuator value, `t_decision` is `t_sensor + decision_ms`. Device stops have their own `msg_id` and never join. In `fog` and `cloud` the rows come from `agri/results/<arch>`, primary broker first. `decision_ms` in `edge` is rule time on the node, and in the other modes `t_decision - t_sensor` across the network.

**Events.**

| Fault | `event` | Source | Meaning of the time |
|---|---|---|---|
| any | `node_lost`, `node_back` | `agri/status/nodewatch` | Detection on the hub. Real for `node`. After a `hub` fault nodewatch starts over and may report these too; analysis reads only the events of its fault |
| `wan` | `wan_down` | `agri/status/fieldfog` | **The moment `fault.sh` announced it, so `detection_s` is about 0 by construction.** Nothing on the hub reports the loss of the WAN: the gateway status goes through the same dead link |
| `wan` | `wan_up` | In `cloud`, the first N1 or N2 message that reached the Cloud broker after the fault, `rx_ts`, node `gateway-hub`. In `edge` and `fog`, `agri/status/fieldfog` | Real recovery in `cloud` |
| `hub` | `link_lost` | The `link_lost` status event of N1 or N2, sent after the reconnect with the moment of the loss, in every mode; and the first `.link_lost` stop of N1 after the fault start | The earliest one counts |
| `hub` | `link_back` | First N1 heartbeat received after the fault end, `rx_ts` | |

**`expected_readings`** in `meta.json`, per device: the larger of two estimates. Cadence: window length divided by the firmware interval, N1 5 s, N2 10 s, in `edge` the 60 s summary. Sequence: per boot, the span of `seq` in `msg_id` minus the ids known to be power messages or device stops. A lost power message counts as a lost reading in the sequence estimate. Readings the sampled node never produced because it was off count as lost, as in the analysis generator. So in F2 `node`, the loss of N2 includes the fault itself.

Other `meta.json` keys: `target` (`field`), `matrix`, `condition` (`experiment`, `rep`, `arch`, `tls`, `fault`, `fault_s`, and `profile`, `devices`, `outage_s`, `store_forward` for the panel), `timing`, `phases`, `window`, `fault` (`down_ts`, `up_ts`, `duration_s`, `exit_code`, `operator_restore_ts`), `firmware`, `firmware_check`, `config` (`channel`, `cfg` per node, `stimulus`, `window_plan`, `slip_s`, `fault_phase_s`, `heartbeats`), `config_check`, `panel_check`, `panel_state_failures`, `gaps`, `warnings`, `brokers`, `messages`, `wan`, `wifi`, `expected_readings`, `clock_offset`, `versions`.

`index.csv`: `run_id,experiment,rep,seed,arch,tls,fault,fault_s,status,window_start,window_end,results,gaps,warnings`. The raw captures also hold `agri/anomaly/+` and every status field, such as RSSI and `buffer_len`.

## Not carried over

| Old code | Why |
|---|---|
| Energy family and operator prompts | Node energy belongs to field F1 |
| `capture.sh`, packet capture | Removed in M3 |
| `summary.json`, per-run statistics | M6 computes them. The old file mixed a second analysis into the orchestrator |
| Fog to Cloud ping check | `validate-profiles.sh` validates profiles. The exit code of `wan-profile.sh` covers a failed switch |
| Local-clock and log fallbacks for outage times | Times now come only from `outage.sh` stdout |
| Prometheus through `docker exec` | Prometheus publishes `127.0.0.1:9090` |
| `/metrics` read with curl on the VM | Metrics ports are published on the mgmt address only. Prometheus has them |

## Tests

Linux: `python3.12 tools/run_tests.py experiments`

Windows: `py -3.12 tools\run_tests.py experiments`

No VM, Docker or real broker. `tests/test_field.py` has its own fake field bed, compares the written columns with `analysis/make_fake_data.py`, and feeds collected runs through the real `analysis.run` when `analysis/.venv` exists; otherwise that one test skips with the reason. `tests/conftest.py` has a fake testbed that answers the remote commands and acts as Prometheus, and it uses `FakeBroker` from `agri_common.testing`. `tests/fake_ssh.py` stands in for the `ssh` program, so the real subprocess code runs. One test uses a real HTTP client against a local fake Prometheus. `tests/test_contracts.py` checks the interfaces against the real files of `infra/`, `router/`, `broker/`, `monitor/` and `services/`, and calls the real `switch-placement.sh --dry-run`. That test skips visibly when bash is missing.
