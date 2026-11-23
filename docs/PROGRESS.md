# Progress

## M0 Skeleton

Done: repository, `v2/initial` branch, layout documents, root README, Makefile, CI, test runner, comment check.

Tests: `tools` package.

Known gaps: Docker, PlatformIO, make and shellcheck are not installed on the development machine, so those checks run only in CI.

## M1 Core services

Done: `services/common`, `sfqueue`, `decision`, `gateway`, `vsensors`, `integration`, three Dockerfiles.

Tests (Windows, Python 3.12): common 98, sfqueue 29, decision 51, gateway 47, vsensors 60, integration 62, all passed, 0 skipped.

Not run: Docker builds, a real Mosquitto, TLS, persistent sessions on a real broker.

Corrected from the old code:
- Readings were deduplicated by `ts` and rejected when stale, so replayed readings were lost. Now `msg_id` is used and there is no age limit.
- Hold time now uses reading timestamps.
- Clean MQTT sessions lost commands during outages. Sessions are now persistent.
- paho buffered while disconnected, which undermined store-and-forward off.
- The gateway added fields and dropped optional ones.
- Sensors published at QoS 0.
- Labels were written for readings that were never published.
- Temperature ranges disagreed between services.
- `ts` is now floored, not rounded.

Removed from the old code: forward and idle roles, self acknowledgement, base model, rule and anomaly environment overrides, `live_first`, other drop policies, WAN status topic, fleet resize.

Choices to review: `GATEWAY_PUBLISHER=auto` always means `sf_queue`; an acknowledgement timeout restores the valve state so the command is issued again; `ACK_TIMEOUT_S` defaults to 30.

Known gap: on 0.25 CPU, anomaly scoring can drop readings. They are counted in `decision_anomaly_dropped_total`, so the analysis must report this counter.

## M2 Broker and infrastructure

Done: `broker/` (fog, cloud, hub configurations, ACL roles, certificate and user scripts), `infra/` (template, netplan, inventory, firewall, chrony, verify, edge-new, WireGuard, Prometheus targets, four compose folders, placement switch).

Tests: broker and infra pass on Windows; 4 `docker compose config` tests skip without Docker and run in CI.

Not run: Docker, a real Mosquitto (ACLs are tested on a model), ufw and iptables, make, WireGuard. The `SSL_CERT_FILE` trust of the Cloud exporter is untested.

Corrected from the old code: Cloud route to field-net added; `max_queued_bytes` raised because 64 MB would cut the queue; `SF_MAX_MESSAGES` set to 660000; ACLs narrowed from `agri/#`; `max_connections` moved under each listener; vsensors restart is `on-failure:3` because a restart truncates labels; SSH no longer open to any source.

Choices to review:
- SSH is allowed from the access VM and the Monitoring VM, by decision of the project owner. The first version allowed only the access VM, which would have blocked the orchestrator.
- DOCKER-USER also covers 1884, 9108, 9109, 9110, 9234, because published ports bypass ufw.
- The `monitor` role cannot read `agri/cmd/+` (least privilege), so the panel shows no command count. `agri/actuator` and `agri/results` carry the outcome.

Known gaps: cAdvisor runs as root; mosquitto-exporter has no healthcheck because its image has no shell. Docker NAT on published broker ports adds a small delay that the thesis text should mention as a threat to validity.

## M3 Router

Done: `router/` with setup, boot, profiles, outage, counters, validation.

Tests: router 141 passed with fake `tc`, `nft`, `ip`, `mosquitto_pub`.

Not run: real `tc`, `nft`, `ip`, `mosquitto_pub`, Linux. netem syntax was checked only against a fake written from tc-netem(8), so `validate-profiles.sh` must pass on the real router before any campaign.

Corrected from the old code: a publish before the sleep extended the outage by up to 10 s; a signal during restore could leave the link down; SIGPIPE could kill the script mid-outage; extra payload fields broke the status schema; the password moved off argv; a stale marker blocked outages; a Docker-only forwarding rule became `iptables FORWARD`. `capture.sh` was dropped because no table used its output.

Known gaps: SIGKILL leaves the link down until the next run or reboot. netem keeps its default 1000-packet queue, which can add about 23 s of delay at 512 kbit/s under overload. Scale runs on `poor` will show this, and the thesis text should mention it.

## M4 Monitoring panel

Done: FastAPI backend, React frontend, Nginx, Prometheus configuration.

Tests: monitor 255 passed. `npm ci`, `npm run lint`, `npm run build` pass on Node 24.

Not run: Docker build, Nginx, a real Mosquitto, Node 22 (CI covers it).

Corrected from the old code: deduplication by `msg_id` instead of `ts`; the one-hour latency rejection removed because it would drop replayed results; invalid flags stop startup so plaintext is never a silent fallback; CSV export uses its own connection. HTTP ingest and `INGEST_TOKEN` removed because they bypassed login.

Known gaps: the panel uses clean sessions, so it misses messages while down. Hub-only data in field edge and fog modes does not reach the panel.

## M4b Observation layer

The owner's addendum arrived after M4, so this milestone holds its work. `panel_summary.json` and the real-output loader test are finished in M6, the hub access and `mgmt_bytes` in M7.

Done:
- SSH is allowed from the access and Monitoring VMs, with addresses from the inventory. The reason is in `docs/testbed.md`.
- Orchestrator: `experiments/state/current.json` and `live.json`, written atomically; textfile `agri_orchestrator.prom` with `agri_run_phase{phase}` and `agri_run_results_total`; `GET /api/internal/broker-state` before warmup ends, where an open panel connection or an unreachable panel makes the run `invalid`, recorded under `panel_check` in `meta.json`. Tests: experiments 185 passed.

- Panel: six pages (overview, live run, campaign, comparison, field, infrastructure) with Recharts, in Turkish and English; broker connections close on any non-idle phase; `/api/internal/broker-state` is on a separate listener published on 127.0.0.1:8081 and not proxied by Nginx; alert rules in `monitor/prometheus/rules/`; `docs/monitoring.md` defines pages, file schemas and `panel_summary.json`. Tests: monitor 363 passed, 1 skipped (promtool, runs in CI). `npm ci`, lint, typecheck and build pass on Node 24.
- Removed from the panel because it computed results: `/api/latency`, percentiles, the old Experiments page, `/api/field/resilience`, `/api/field/devices`.

Not verified: alert rules have not been executed here, so CI is their first run. `broker_*` metric names come from memory of the exporter and need checking on a real exporter. The CI promtool download has no checksum.

Manual: `mkdir -p ../experiments/state ../experiments/data ../analysis/out` before the panel compose.

- `meta.json` records `profile_check` from `tc qdisc show` on the router; a mismatch makes the run invalid. The parser was tested only against sample output written from memory, so run it on the real router before a campaign: a format mismatch would mark every run invalid.

Manual: `textfile_dir` on Monitoring is root-only after `prepare.sh`. Run `sudo bash infra/textfile-writer.sh --user <ssh.user>`, or the alert metrics stay missing and the orchestrator only warns.

Validity finding: a result exists only per valve command, so latency samples are few. Measured over 200 seeds, 10 devices, 600 s: `TIME_SCALE` 60 gives a mean of 10.3 results (minimum 2), 360 gives 29.2 (minimum 17). The pilot had zero results in 84 of 200 seeds at 60 and in none at 360. The matrices now use 360. Message-level p99 at low device counts remains weak, so the run-level statistics carry the interpretation.

## M5 Virtual orchestrator

Done: `experiments/` with matrices, run loop, collection, invalid and incomplete logic, resume from the state file. `experiments/README.md` documents the run data layout.

Tests: experiments 147 passed with fake SSH, broker and Prometheus. Dry-run: full 324 runs, 108 conditions, 3 d 6 h; pilot 10 runs, 44 min 30 s.

Not run: real SSH, Docker, Mosquitto, Prometheus. `compose.sh up -d vsensors` under `--no-fleet` relies on Compose activating a targeted profile, which is unverified.

Changed from the old code: outage times come only from `outage.sh` stdout; stopping sends TERM with `sudo -n pkill -TERM -x outage.sh`, because closing the session does not stop it; exit 4 stops the campaign; the energy family, `summary.json` and the ping check are gone.

Choices to review: `anomaly_rate` 0.02; `interval_s` {5, 1} replaces `rate_hz`; missing router counters or chrony data also give `incomplete`.

Manual: `setup-router.sh` writes no sudoers rule, so the operator must allow `sudo -n` for the router scripts and `pkill`.

## M6 Analysis

Done: `analysis/` with `python -m analysis.run <data> [--matrix NAME] [--out DIR]`. All tables and figures per RQ, run-level statistics with exact or seeded Monte Carlo permutation Kruskal-Wallis, Dunn with Holm, epsilon squared, the power model, the field tables, `panel_summary.json` per RQ and `manifest.json`.

Tests: analysis 65 passed, including a byte comparison of PNG, SVG, CSV and JSON across two folders and `PYTHONHASHSEED` values. `monitor/tests/test_comparison_real_output.py` loads the same output through the panel loader; `analysis` now runs before `monitor` in `tools/packages.txt`, so CI runs that test instead of skipping it.

Not run: real campaign data.

Changed from the old code: Router is out of the `roles_included` energy sum; p99 is suppressed below n=100; the exact or Monte Carlo permutation p was added.

Corrected in the panel: `monitor/app/campaign.py` read `profile_check.ok`, but the orchestrator writes `status`, so the column always showed a dash.

Choices to review: scalability limits of 500 ms p95 and 1 % loss are assumptions, see Revision 1 for the sensitivity limit.

Anomaly finding: F1 is close to chance level and this is a method mismatch, not a bug. The Isolation Forest scores absolute levels with no temporal context, while `stuck` and `drift` stay inside the normal range. Over 200 device-runs per row:

| `TIME_SCALE` / interval | Flag rate | Precision | Recall | Point F1 | Episode F1 |
|---|---|---|---|---|---|
| 60 / 5 s | 0.718 | 0.020 | 0.747 | 0.039 | 0.113 |
| 360 / 5 s | 0.088 | 0.025 | 0.112 | 0.040 | 0.044 |
| 60 / 1 s | 0.522 | 0.028 | 0.692 | 0.054 | 0.059 |
| 360 / 1 s | 0.506 | 0.022 | 0.524 | 0.042 | 0.068 |

Labels and scaling were ruled out, and training on clean data moved F1 only from 0.040 to 0.044. About 1.85 episodes are scored per 10-device run at 5 s, none in 14 of 100 runs, and none in the pilot at 5 s. The detector is unchanged, because the method is in the specification. Options for the owner: keep it and state the limit, or add temporal features (point F1 about 0.17, the best of 12 variants on the same seeds, so optimistic). The analysis reports F1 beside the chance baseline, as a validity check since Revision 1.

## M7 Field system

Done: `services/nodewatch/`; `field/` with `prepare-hub.sh`, access point templates, `switch-mode.sh`, `fault.sh`, `wan-counter.sh`; field target in the orchestrator with `field-f1.yml` (18 runs) and `field-f2.yml` (36 runs); hub panel access from the addendum: `infra/access/hub.conf.example`, `infra/access/forward-hub.sh`, the Monitoring route in netplan, a hub role in `firewall-role.sh`, a separate monitor listener in `broker/hub/mosquitto.conf`, and the `mgmt_bytes` column.

Tests: nodewatch 29, field 103, broker 108, infra 381 passed and 4 skipped, monitor 389 passed and 1 skipped, experiments 299. `experiments/tests/test_field.py` runs fake field runs through the real `analysis.run`.

Not run: real nftables, hostapd, dnsmasq, WireGuard, ufw or iptables, Docker, Mosquitto `per_listener_settings`, Linux.

Choices to review: the field orchestrator runs on Monitoring, see Revision 2; it asks the panel's `broker-state` over SSH through the tunnel, and an answer without `hub` makes the run invalid. VPN `:1883` maps to container port 1884 with its own password and ACL files. F2 runs with TLS off, because the specification names no level. WAN and Wi-Fi counters run only in F1.

Known gaps: `wan_down` is the moment `fault.sh` announces it, so WAN `detection_s` is about 0 by construction. Hub `link_lost` exists only after a `.link_lost` stop, otherwise `detection_s` is empty. `wan_messages` is empty if the gateway restarted. `expected_readings` is an estimate: a lost power message can count as a lost reading, and N2 loss in a node fault includes the outage. Latency samples exist only per pump action, so an operator may have to wet or dry the probe during a run. `TargetDown` fires while the hub is off. The panel shows long phases of a field run as stale.

Manual: hub WireGuard keys, `forward-hub.sh` on the access VM, the Monitoring static route, hub certificates and users, `prepare-hub.sh`, SSH keys and sudoers, reflashing the nodes at the prompts.

## M8 Firmware

Done: `firmware/` with two roles, three modes, TLS on and off, safety behaviour, native tests. Rule vectors are the same file the decision service uses.

Tests: `pio test -e native` 39 passed with a 32-bit MinGW g++; `pio run` built all 4 environments without `secrets.h`; pytest 65 passed.

Not run: real devices, Linux, a real broker, a TLS handshake, driver code. mbedTLS IP SAN matching is unverified, so the hub certificate carries both `hub.agri-field` and `192.168.50.1`.

Beyond the specification: no flow for 10 s closes the pump; a 10 min lockout follows the maximum run time. `MODE` is a build flag, so a mode change means reflashing.

Superseded by Revision 1: the firmware first sent placeholders for fields a node does not measure. It now omits them.

Corrected in `services/decision`: it ignored closes started by the device and stayed open, so irrigation never resumed. It now follows the reported state.

Manual: `n1` and `n2` users, `include/secrets.h` per node, calibration of soil, rain and flow (committed values are not measurements), a 10 kOhm pull-down on GPIO26, fixed leases for the MAC addresses.

## Decisions and corrections

- `barisshn35/agri-iot-v2` did not exist at the start. It was created as a private repository at the owner's request.
- The old `storage` archiver service is not carried over. The orchestrator subscribes to both brokers during a run.
- The old full matrix had a virtual `energy` family. Node energy now belongs to the field F1 matrix, so the virtual full matrix has 324 runs (270 latency, 54 outage).
- Edge placement has no broker on the Edge VM, as in the old design. `docs/placement.md` records this as a threat to validity.

## M9 Final state

All milestones are done. Nothing has run on a real VM, device, broker or Docker host, so the first real run is also the first integration test.

Last full run, after Revision 2, on Windows, Python 3.12, `py -3.12 tools/run_tests.py`:

| Package | Passed | Skipped |
|---|---|---|
| tools | 16 | 0 |
| services/common | 142 | 0 |
| services/sfqueue | 29 | 0 |
| services/decision | 79 | 0 |
| services/gateway | 54 | 0 |
| services/vsensors | 60 | 0 |
| services/nodewatch | 29 | 0 |
| services/integration | 62 | 0 |
| broker | 108 | 0 |
| infra | 389 | 4 (`docker compose config`, runs in CI) |
| router | 141 | 0 |
| analysis | 132 | 0 |
| monitor | 399 | 1 (promtool, runs in CI) |
| field | 104 | 0 |
| experiments | 305 | 0 |
| firmware (pytest) | 71 | 0 |

Next step: the owner reviews and merges the pull request. Before any campaign, run on real systems: `validate-profiles.sh`, one `tc qdisc show` through the `profile_check` parser, the `broker_*` metric names, and the pilot matrix.

## Revision 1, owner's corrections

### 1. Hub may only answer

Done: `infra/access/forward-hub.sh` writes two rules for the hub VPN address to `/etc/ufw/before.rules`, in `ufw-before-forward` and `ufw-before-input`: `ESTABLISHED,RELATED` accepted, everything else dropped. They come ahead of the stock rules and of the rule that lets VPN clients into mgmt-net. `docs/testbed.md` has the threat model. The known gap is gone.

Superseded by Revision 2, which moved the orchestrator to Monitoring. Consequence at the time: the field orchestrator ran on the hub and opened SSH and MQTT connections to Cloud and Monitoring through the tunnel, which this rule forbids. It now runs on an operator machine on the hub uplink network, which is also a WireGuard client. It reaches the hub over SSH and captures the hub broker through `ssh -L`. `hub_ssh_host` is a new required setting. The hub no longer holds an SSH key for Cloud or Monitoring, and the Cloud capture no longer crosses the hub tunnel, so `mgmt_bytes` holds only scrapes and panel traffic. The operator machine must stay connected for a campaign, and run windows and `rx_ts` now use its clock, so an offset above 0.5 s to the hub makes a run `incomplete`.

Tests: infra 387 passed and 4 skipped, experiments 306 passed. Not run: real iptables, ufw, ssh forwarding, an operator machine.

### 2. Unmeasured fields are optional

Done: `humidity`, `soil_moisture` and `temp_c` are optional in `sensor.json`, and a reading with no measurement at all stays invalid (`missing_field`). The field role sends no `humidity` or `temp_c`, the climate role no `soil_moisture`, and the placeholder code is gone. The decision service makes no rule decision without `soil_moisture`, and the Isolation Forest uses the fields a device actually sends. The analysis and the panel treat absent values as no data. Virtual runs are unchanged: readings with all three fields score the same as before, and `rule_vectors.json` did not change.

Changes to review: the N1 model now uses only `soil_moisture` and its change, so it has no temperature input; adding `soil_temp_c` would not affect virtual runs. A failed sensor now publishes the rest of the reading instead of withholding it. If the field set of a device changes, its window and model restart, so it gives no scores until it retrains. `monitor/app/db.py` removes the old `NOT NULL` columns from existing panel databases at startup, because `INSERT OR IGNORE` would otherwise drop N1 and N2 readings silently.

Tests: common 116, decision 71, gateway 50, vsensors 60, integration 62, analysis 66, monitor 394 passed and 1 skipped, experiments 306, firmware pytest 67, `pio test -e native` 41, `pio run` 4 environments. Frontend lint, typecheck and build pass.

### 3. F1 is a validity check

Done: the detector and its parameters are unchanged. RQ3b has a new main table and figure, `rq3b_compute_traffic_table` and `rq3b_compute_traffic_chart`, with inference time, CPU, memory and traffic per architecture. Precision, recall, F1, flag rate, chance baseline and zero-episode counts moved to `rq3_anomaly_validity_table`, and `rq3_anomaly_f1` and `rq3_anomaly_table` are gone. `docs/anomaly-detection.md` states the limit and why F1 is about 0.04.

Corrected while writing it: the investigation's statement that contamination 0.02 caps point F1 at about 0.66 could not be reproduced, so it is not in the document. "Equals chance" became "close to chance", because the measured point F1 is up to 0.013 above the chance value.

Choice to review: RQ3b CPU and memory sum all services on the Edge, Fog and Cloud VMs, like `rq3_cpu`, including `vsensors`. This is labelled in the table, but it dilutes differences between architectures.

Not run: the comparison page in a browser, real campaign data.

### 4. Scalability limit with a sensitivity threshold

Done: `analysis/scalability_limits.json` holds the named limits: primary 500 ms p95 and 1 % loss, sensitivity 1000 ms p95 and 1 % loss. It is an input in `manifest.json`. `scaling_limits.csv` and `rq1_scaling_limits_table` report both side by side per architecture and profile, the scaling charts mark both, and the panel shows them. `--limits FILE` replaces `--limit-p95-ms` and `--limit-loss-pct`. An invalid file exits 2 and leaves the old output in place.

Tests: analysis 96 passed, monitor 395 passed and 1 skipped. Not run: the comparison page in a browser, where labels of several markers may overlap.

### 5. Full matrix count

`python run.py matrices/full.yml --dry-run` gives 108 conditions, 324 runs, 280800 s, 3 d 6 h 0 min.

| Family | Factors | Conditions | Repeats | Runs | Time |
|---|---|---|---|---|---|
| `latency` | arch 3 x profile 3 x devices 5 x interval 2 | 90 | 3 | 270 | 2 d 12 h 22 min |
| `outage` | arch 3 x outage 3 x store-and-forward 2, on `rural`, 100 devices, 5 s | 18 | 3 | 54 | 17 h 37 min 30 s |

A `latency` run takes 805 s: warm-up 60, measure 600, drain 15, cool-down 10, overhead 120. An `outage` run takes 1175 s on average. The specification says about 330 runs and 3 d 7 h. The difference is the virtual energy family, removed because node energy belongs to field F1.

## Revision 2, owner's corrections

### 1. Matrix factors explained

Done: `experiments/README.md` explains the 2 in 3 x 3 x 5 x 2, which is `interval_s {5, 1}`, and the energy family: it exists only in the old repository, as six ESP32 power runs, and was left out in M5, commit `027e39d` of 2026-11-03, because a virtual run has no ESP32 and node energy belongs to `field-f1`.

### 2. Field orchestrator on Monitoring

Hub time source before this change: `prepare-hub.sh` installed `infra/chrony/setup.sh server --allow 192.168.50.0/24` with the default upstream, `pool ntp.ubuntu.com iburst maxsources 4`, over the uplink, and `local stratum 10 orphan`. So the hub had a time source of its own, separate from Monitoring and Cloud.

Done: the orchestrator runs on Monitoring and connects to the hub at 10.30.0.2 over SSH. The access VM forwards 22/tcp from Monitoring, and the hub allows it on `wg0` from Monitoring. The ban on new connections from the hub stays, with one exception: UDP 123 to Monitoring. The hub chrony now uses `server 10.20.0.10 iburst` and stays the server for the field network. The hub broker is captured on the monitor listener with the `monitor` user. The operator machine, `field_forward.py`, `hub_ssh_host`, `hub_forward_port` and the operator clock check are gone.

Check before a campaign: a hub capture and SSH sessions now cross the tunnel, so they count in `mgmt_bytes` and use the uplink. They stay out of data leaving the field, which is only Cloud:8883. If the tunnel is down, the hub loses its upstream time and serves the nodes from `local stratum 10 orphan`, and hub commands fail, so the run is `failed`. If the access VM is on Monitoring, chrony on Monitoring needs `--allow 10.30.0.2/32`, in `docs/field-system.md`.

Tests: infra 389 passed and 4 skipped, field 104, experiments 305. Not run: real iptables, ufw, chrony, ssh through a real tunnel.

### 5. Threshold labels on the comparison page

Done: markers at one position are grouped into a numbered badge above or beside the plot, and the full text is in a numbered legend under the chart, so labels cannot collide at any width. Coincident lines are stacked segments, each with its series colour and its own dash for primary or sensitivity.

Checked in a browser against a local stub and a fixture copy with 13 markers, 6 of them at one x value: screenshots at 1280 in Turkish and English, 768 in English, 375 in Turkish and English; 320 in English by a DOM check. No badge overlapped or clipped. `npm run lint`, `typecheck`, `build` pass. The check after the last width change covered 375 in English only.

Changes to review: a threshold outside the data range now stays visible and extends the axis, so a threshold far above the data squashes the curves. Marker lines tied to a series use the series colour. The y axis is 76 px wide, which also applies to the live run page, not opened in a browser.

Not run: the real backend, real analysis output, 320 and 768 in Turkish. Seen and left: the bottom navigation breaks "Infrastructure" mid-word at 375 px. Markers 1 px apart have separate badges but their lines nearly coincide.

### 4. N1 model and sensor status

Done: a device that sends `soil_temp_c` uses it as an anomaly feature, so N1 has soil moisture, its change and soil temperature. Virtual sensors never send it, and a test shows their scores match an independent four-column model. The optional `sensor_faults` field names failed sensors on a reading. A field in it cannot carry a value. The firmware sets it, the gateway passes it through, `readings.csv` and the panel database keep it joined by `;`, `field_sensors.csv` counts it in `faults`, and the field page shows it.

Behaviour to review: N1 loses its anomaly model at each DS18B20 fault and at each boot, because the field set changes, and gives no output for 60 samples, about 5 minutes. In a quick check on synthetic data over 6 seeds, a 95 % soil spike scored below 0 in 4 of 6, and a 45 C soil temperature spike alone in 1 of 6, though it always lowered the score. If the soil probes fail, a reading with only `soil_temp_c` and `soil_moisture_30` now trains a one-feature model. A reading in which every sensor failed is still not published, so its faults are not reported. An edge summary names a field only if it had no valid value in that window. A missing BME280, or a BMP280 on N2, is a fault on all three of its fields.

Tests: common 142, decision 79, gateway 54, vsensors 60, integration 62, firmware pytest 71, `pio test -e native` 45, `pio run` 4 environments. Frontend lint, typecheck and build pass.

Not run: the field page in a browser, real hardware. The panel CSV export does not include the field.

### 3. Resource tables by service

Done: RQ3b CPU and memory come only from the decision service that decided in that run's placement, as `decision_cpu_cores` and `decision_memory_mb`. With several Edge VMs in edge placement they are summed. A `decision` series on another VM is ignored, and if the deciding VM has no series the cell is empty, not 0. In RQ3a `vsensors` is out of the Edge total and has its own row, `load_generator`, in `resources_roles`, `rq3_cpu` and `rq3_memory`. In fog and cloud placement the Edge role is then 0, because Edge VMs run only `vsensors` there.

Settled below: the server power estimate used VM CPU, which still included `vsensors`, and `resources_vm` still does. The effect is 6 W per `vsensors` core. In fake data it is 1 % of the total at 10 devices, about 1.7 % at 100, about 4 % at 500, and almost the same for each architecture, so differences between architectures barely move. These are fake numbers.

Tests: analysis 114 passed, monitor 399 passed and 1 skipped. Not run: the panel page for these series in a browser, real campaign data. No check was added for one Edge VM lacking a series in edge placement; such a run carries a `container_series` gap.

### 6. Server power without the load generator

Done: `vsensors` is out of the server power estimate. On each Edge VM `load_generator_w_tahmini` is 6 W times the `vsensors` CPU cores, limited so that the VM never falls below its idle power, and `edge_w_tahmini` is the rest. The two add up to the former Edge value. The load generator enters neither `total_w_tahmini` nor `wh_per_1k_readings_tahmini`, and it has its own series in `rq3_server_energy_estimated`.

Changed in section 7: the idle power of the Edge VMs first stayed in the total in every placement. `resources_vm` stays the plain VM measurement, including `vsensors`. A run with an Edge VM lacking the `vsensors` CPU series has an empty total and the `no_vm_cpu` warning.

Tests: analysis 120 passed, monitor 399 passed and 1 skipped. Not run: the chart in a browser, real campaign data.

### 7. Idle power by placement

Done: The idle power of a VM counts in the architecture total when the VM runs an architecture service in that placement: the decision service, the broker or the gateway, per `infra/compose/placement.tsv`. In the `edge` placement the idle power of the Edge VMs stays in the total. In `fog` and `cloud`, where they run only `vsensors`, it goes to `load_generator_w_tahmini`. `analysis/config.py` reads `placement.tsv`, and `manifest.json` records its hash. The rule is in `docs/placement.md` and `analysis/README.md`.

Effect to read the results with: the `edge` total now carries the idle power of every Edge VM, 3 W per vCPU, and the other two do not, so the gap grows with the Edge VM count. With two Edge VMs it is 6 W.

Changed in section 8: in `fog` and `cloud`, `edge_w_tahmini` first kept the CPU above idle that `vsensors` does not explain.

Tests: analysis 130 passed, monitor 399 passed and 1 skipped. Not run: the chart in a browser, real campaign data.

### 8. Whole Edge VMs as load generator

Done: in `fog` and `cloud`, where the Edge VMs run only `vsensors`, their whole estimate goes to `load_generator_w_tahmini`: idle power, `vsensors` and the monitoring tools. `edge_w_tahmini` is 0 and enters no total, as the `edge` row of `resources_roles` is in those placements. These placements no longer need a `vsensors` CPU series. In the `edge` placement nothing changes. `docs/placement.md` and `analysis/README.md` state the rule.

Effect to read the results with: the `edge` total carries the idle power and monitoring tools of every Edge VM, and the other two totals do not, so the gap grows with the Edge VM count.

Tests: analysis 132 passed, monitor 399 passed and 1 skipped. Not run: the chart in a browser, real campaign data.


### 9. Expected power results

Done: `docs/placement.md` states as expected behaviour, with the owner's reasons, that the `edge` total is higher and grows with the Edge VM count, and that `fog` and `cloud` totals need no `vsensors` series. Documents only.

## Profile validation criterion

Before: `validate-profiles.sh` used 200 pings at baseline + 2d + serialisation ±10 %, at least 2 ms; an mdev check at ±35 %; ping and UDP loss at 3 binomial sigmas, at least 0.5 %; UDP rate at 125 % for 15 s against rate x 1400/1442 ±10 %; TCP as information. `profile_check` compares `tc qdisc show` with the profile and generates no traffic. `wan-profile.sh` gives netem no limit and no child qdisc.

Done: the script now applies the thesis criterion, with values from `profiles.conf`: 1000 pings with a mean RTT within ±10 % of 2d; loss within the 95 % Wilson interval of q = 1 - (1 - p)^2; iperf3 UDP at 1.2r for at least 20 s with at least 0.9r(1 - p) at the receiver; `info` for a profile without a rate. `rtt_bounds`, `round_trip_loss`, `wilson_interval`, `udp_offered_bps` and `udp_floor_bps` are pure functions. The CSV is `profile, metric, target, measured, lower, upper, result`. The `clear` baseline, the mdev check, the separate UDP loss run and the TCP run are gone. `profile_check` and the netem queue are unchanged; new tests read jitter and rate from sample `tc` output, and a dry-run test shows `wan-profile.sh` sets no limit and no child qdisc on any profile. `docs/testbed.md` states the criterion.

Choices to review: a profile without a rate is offered 100 Mbit/s (`--no-limit-udp-bps`), so its value cannot show more than that. A 95 % interval rejects about 1 in 20 correct measurements.

Not run: real `ping`, `iperf3`, `tc`. The sample `tc` lines are written from the expected format, not captured. Run `validate-profiles.sh` on the real path before a campaign.

Second round: each profile now has `rtt_mdev_ms` and `baseline_rtt_ms` (100 pings with the profile removed, before it is applied) as `info`. `error` is a new result: `ping` or `iperf3` did not run or their output could not be read, on any profile including `good`, and the script exits non-zero. `info` is only for a measured value without a threshold. `--current` has no baseline row, because it cannot remove the profile. `infra/README.md` now says NSX Edge gateway and gives the WireGuard reason.

Tests: router 202 passed, experiments 312 passed.

Third round: `target` of `rtt_mdev_ms` now follows the distribution in `profiles.conf`, through the pure function `mdev_target`: √2 × jitter with `normal`, √2 × jitter / √3 without a distribution, empty without jitter. That gives good 1.633, rural 21.213, poor 56.569 ms. The row stays `info`. `docs/testbed.md` says how to read it.

Tests: router 208 passed, experiments 312 passed.


## After PR #2

PR #2 (`feature/profile-validation`) is merged into `main` as `2e96329`. On `main`: router 208 passed, experiments 312 passed.

Next steps, in this order: set up the VMs, run `router/validate-profiles.sh` on the real path, then run `experiments/matrices/pilot.yml`.

## chrony stays enabled

Before: `infra/chrony/setup.sh` ran `systemctl enable chrony` and then `timedatectl set-ntp false`. With chrony installed, the NTP service `timedatectl` manages is chrony, so that command stopped and disabled it. Seen on a real VM: after `prepare.sh`, `chrony.service` was `disabled` and `inactive`, and the journal showed `chronyd exiting` 2 s after the restart. The same happens on Monitoring in server mode and on the hub.

Done: the `timedatectl set-ntp` line is gone. `systemd-timesyncd` is disabled on its own, with `systemctl disable --now systemd-timesyncd`, only when its unit exists. The config is installed, chrony is restarted when the config changed, and the last step is `systemctl enable --now chrony`, in client and server mode. `--dry-run` now prints these commands with a `[dry-run]` prefix instead of stopping after the config. `infra/README.md` gives the check after setup: `systemctl is-enabled chrony` is `enabled` and `chronyc sources` lists Monitoring.

Tests: infra 392 passed and 4 skipped. New: the dry-run in client and server mode has no `timedatectl set-ntp`, ends with `systemctl enable --now chrony`, and no command after it stops or disables chrony. The script text has no `timedatectl` and disables only `systemd-timesyncd`. These three tests fail on the old script.

Not run: the script on a real VM. Run `prepare.sh` again on the template and check `systemctl is-enabled chrony` and `chronyc sources` after a reboot.

## Upstream sync

Before: in the `edge` and `fog` placements nothing reached the Cloud VM. In campaign data the router WAN counters did not change during a run and the Cloud broker received 0 messages, while the thesis plan has the cloud keep an archive.

Done: `UPSTREAM_SYNC=on|off`, default `off`. With `on`, in `edge` and `fog`, the decision service publishes result events, anomaly events (`is_anomaly: true`) and per-device summaries of `SYNC_SUMMARY_S` seconds (default 60) on `sync/event/<device_id>` and `sync/summary/<device_id>` of the Fog broker. The Fog gateway forwards them over wan-a, the router and wan-b to the Cloud broker through a second store-and-forward queue that follows the run's store-and-forward setting. Edge VMs have no route to wan-b, so in `edge` the Fog VM runs the gateway as a forwarder only, added by `infra/compose/placement-sync.tsv`. In `cloud` the setting has no effect. ACL templates grant the `sync/` topics to Fog `decision` and `gateway` and to Cloud `gateway` and `monitor`. `sync_*` metrics are registered only when sync is active. `sfqueue` takes a metric prefix and can turn off status messages. `docs/upstream-sync.md` describes the path, topics, formats, counters and defaults.

Orchestrator: matrix factor `sync` (default `false`), run id suffix `-sy1` only for sync runs, matrix key `points` for named factor combinations, `RUN_ID` limit 48 in the matrix and in `vsensors` (the longest sync run id has 42 characters). Every run sets `UPSTREAM_SYNC`, the capture reads `sync/#` on the Cloud broker, `sync.csv` and `messages.sync` hold what arrived, `sync_settings` the effective setting per service, and `sync_check` makes a sync run `invalid` when a part of the window outside the outage has no sync arrival. `experiments/matrices/sync.yml`: 90 runs (latency 54, outage 36), estimated 23 h 49 min 30 s, each the twin of a `full.yml` run. `full.yml`, its sha256 and its plan are unchanged.

Choices to review: a reading counts in the window in which it arrives at the decision service; a device without readings in a window gets no summary; a window still open when the service stops is not sent; the forwarder reuses the Cloud user `gateway-fog` with client id `gateway-fog-sync`. Before running `sync.yml`, the broker ACL files must be rebuilt from the new templates (`experiments/README.md`, "Upstream sync campaign").

Tests: common 152, sfqueue 32, decision 85, gateway 64, vsensors 60, nodewatch 29, integration 70, broker 112, experiments 453, infra 506 passed and 7 skipped, field 104, analysis 132, monitor 392 passed and 8 skipped, firmware 71, tools 16, router 242 passed and 12 skipped; comment check passed. New tests: summary windows, events and ids, off mode without sync topics or metrics, outage with and without store-and-forward, edge and fog delivery to the fake Cloud broker and cloud ignoring the setting, matrix factor and plans, `sync_check`, ACL grants, `switch-placement.sh` with sync. On this Windows machine the full infra run stops inside `tests/test_docker_daemon.py` with exit 57005 on `main` as well; that file passes alone (13) and the other infra files pass (493 and 7 skipped).

Not run: real brokers, Docker, the VMs. Shellcheck and the compose validation run in CI only.

## Sync clients in the session purge

Before: the `reset` phase emptied the sessions of `vsensors-<edge>`, `gateway-<node>`, `gateway-<node>-up`, `decision-<node>` and the orchestrator, but not of the upstream sync forwarder `gateway-<node>-sync`, which keeps a persistent session on the Cloud broker.

Done: `agri_common.sync.forwarder_client_id` names the forwarder client; the gateway uses it, and `experiments/agri_exp/sessions.py` adds it for every Edge VM, `fog` and `cloud` to the clean-session purge. Tests: queues left in `gateway-fog-sync` and `gateway-edge1-sync` are emptied and the stored-messages check passes; without the new ids the same queues fail the run; without any sync session the purge passes. The dry-run output changes only in the two purge lines per run, which now list the `-sync` ids.

## Anomaly scoring in a separate process

Before: in Fog and Cloud the command latency after `t_decision` rose by about 12 ms once the models were trained. Scoring runs on a thread of the decision process; paho queues the command in `publish()` and the network thread writes it on its next loop, and the scoring thread woken by `put_nowait` takes the GIL first. Edge, with one vCPU, showed about 2 ms.

Done: `ANOMALY_MODE=thread|process` in the decision service, default `thread`, unchanged. With `process`, scoring and training run in a `spawn` child process with a bounded input queue of `ANOMALY_QUEUE_SIZE`; a full queue drops and counts the reading as before. Results return through a result queue and a thread of the main process publishes the anomaly, the sync event and the metrics as in `thread`. The main process does not import scikit-learn or numpy. `decision_anomaly_mode{mode="process"}` is registered only in `process`. SIGTERM stops and reaps the child; a dead child makes the service exit with code 1. Orchestrator: factor `anomaly_mode` (default `thread`), run id suffix `-ap1`, `--set ANOMALY_MODE=process` only for process runs, both modes with the default memory limits, `anomaly_mode_check` in `meta.json` (a mismatch makes the run `invalid`). An experiment name may now repeat as long as run ids stay unique. `experiments/matrices/procml.yml`: 36 runs (27 process, 9 thread), estimated 8 h 3 min. The dry-run output of `full.yml`, `sync.yml` and `pilot.yml` with `--detail all` is byte-identical to `main`.

Memory, measured in CI in a Linux container with `cpus 0.25` (run 44625013215; 50 devices, 10 readings/s, 650 s, 100 trainings, no drops, no OOM): cgroup `memory.peak` 156.5 MB in `thread` and 185.5 MB in `process`, the same at 256m and 320m. Both modes therefore keep the Edge default of 256m; `DECISION_MEM_LIMIT` stays in the Edge compose file for manual use. An earlier native Windows measurement (220 MB and 258 MB working set) overstated the Linux values.

