# Monitoring

The panel is the observation layer of the experiments. Two rules do not change:

- The panel does not interfere with a measurement.
- The panel computes no results. It shows analysis output. Live values carry the label "indicative" ("gösterge amaçlı").

## Non-interference rules

| Rule | How | Reason |
|---|---|---|
| No broker subscription during a run | A background task reads `current.json` about every 2 s (`STATE_POLL_S`). Any phase other than `idle` closes every broker connection. Only `idle` opens them | An extra subscriber loads the Fog VM in `edge` and `fog` and the Cloud VM in `cloud`, which would bias the comparison between architectures |
| Safe side when in doubt | Missing file: idle. Missing state folder, broken JSON, no `phase`: phase `unknown`, connections closed. Old `updated_at` while not idle: shown as stale once `updated_at` is older than `STATE_STALE_S` and the planned phase end, when there is one, is also more than `STATE_STALE_S` past. The orchestrators write `current.json` only at a phase change, so a 900 s measurement is not stale while its end is ahead. Connections stay closed either way | A crashed orchestrator must not let the panel reconnect during a run it cannot see |
| Before the first state read | Connections are closed. The first poll happens before the panel serves requests | A restart during a run must not connect even briefly |
| Field F1 runs | The same rule closes the hub connection (`HUB_MQTT_*`, off when empty) | Addendum section 7 |
| Orchestrator check | Before warm-up ends the orchestrator reads `GET http://127.0.0.1:8081/api/internal/broker-state`. Open means the run is `invalid` | Detects a broken rule instead of trusting it |
| No write access | The only mutating routes are `POST /login` and `POST /logout`. The panel cannot start or stop runs or change network or placement. The broker `monitor` role only reads | The panel faces the internet |

The latency between a run start and the close is at most one poll, well inside the warm-up. Outage intervals on the live page are recorded in memory from the same poll, so a panel restart forgets those of the current run.

### Internal listener

`/api/internal/broker-state` answers without login, only on a separate listener on port 8081, published as `127.0.0.1:8081` on the host. Checking the client address in the application would not work, because with Docker publishing the source is the Docker gateway.

```json
{"connected": false, "brokers": {"fog": false, "cloud": false, "hub": false}}
```

`connected` is the true socket state: a socket counts as open from the start of the connect until it is closed, including before the broker accepts it. A client that failed to close stays reported as open. The route does not exist in the public application, and Nginx returns 404 for `/api/internal` and has only port 8080 as upstream.

## Pages

| Page | Content | Source |
|---|---|---|
| Overview | Unexpected alerts grouped by VM, mode, phase, placement, profile, WAN state, run calendar, and the testbed in four views: Map (2D transit diagram), Layers, 3D and Table. The 3D view stacks the layers as floors, colours stations by VM health, draws the line in service thick, breaks wan-a and wan-b in an outage, moves particles at a speed set by the fog broker message rate and the WAN byte rates, and opens a side panel with services, CPU, RAM and clock offset for a clicked station | `GET /api/status`: Prometheus `up`, alerts, broker message rate and `agri_wan_*_bytes_total` rates, `current.json`, `topology.json`; the side panel reads `/api/vms` only while open |
| Resources | One card per server in layer order (or worst first, or as a list): health, CPU with its last 15 minutes, memory and root disk used of total, network rates, load over cores, CPU steal, clock offset, uptime, container count and the two busiest containers. CPU above 85 %, memory above 90 %, disk above 85 %, steal above 5 % and an offset of 1 ms or more colour the card; they raise no alert | `GET /api/resources`: Prometheus node and cAdvisor queries plus two 15 min range queries, cached for one scrape interval |
| Run | "Indicative values, not results" banner. Run id, matrix, placement, profile, devices, store-and-forward, WAN, campaign n/N. Run calendar with phase progress and countdown. Message rate, latency p50 and p95, store-and-forward queue, anomaly coverage (detected over injected, last 10 min), missing results, outage count. Charts of the 10 s windows with outages shaded. Step timeline of the active run with state, start, duration and the error of the failing step; check badges (passed, warning, failed, pending) with the reason; time to the end of the phase and of the run, the campaign end as a clock time and the runs left; a warning band while the orchestrator waits for the operator and a red band when the campaign stopped with an error or the state is stale; the last five runs with status, reason and duration | `current.json`, `live.json`, Prometheus `decision_anomalies_total` and `vs_anomalies_injected_total` (cached for one scrape interval), `progress.json`, run `meta.json` |
| Campaign | Progress by family and round, estimated end, run list with status, reason, clock offset, profile check, store-and-forward check, duration. Filters and CSV. Date filter (24 h, 7 d, 30 d, 90 d, 1 year, all), matrix choice, 50 runs per page, the step a run failed at, and on click the same step timeline and checks from its `meta.json`. The list reads `meta.json` files, so database and Prometheus retention never shorten it | `<data>/<matrix>/*/meta.json`, `campaign.json`, `current.json` |
| Comparison | Selected analysis output with manifest summary, charts, tables, source file and CSV link | `<analysis output>` |
| Field | Field line: N1 and N2 on Wi-Fi to the hub, WireGuard tunnel to access, hub broker and nodewatch state. N1: soil moisture at 10 and 30 cm, DS18B20, pump, flow (no flow when the confirmation `msg_id` ends in `.no_flow`), decision time, INA219 power, current, voltage. N2: BME280 temperature, humidity, pressure, BH1750 light, rain. Both: last message age, RSSI, uptime, buffer, failed sensors. Hub: mode, TLS, WAN, fault.sh events. Missing values show "—". Timeline and charts below | SQLite, filled from brokers only while idle; during a run the message age comes from `nodewatch_last_seen_timestamp_seconds` and tunnel and broker from the hub targets of `/api/status` |
| Infrastructure | VM and container metrics, broker rates, chrony offset and frequency correction (ppm), disk, CPU steal, target health, ingestion state | Prometheus, panel counters |
| Network | Profile expected by the orchestrator against the profile active on the router (`agri_router_profile_info`), match or mismatch during a run, last `profile_check` of the newest matrix, WAN state, wan-a and wan-b bytes per second sent and received, and their chart | `GET /api/network`: Prometheus, `current.json`, run `meta.json` |
| Alerts | Unexpected alerts grouped by VM, and every Prometheus rule alert of the selected range (24 hours by default) with start and duration; rules folded into the state model are shown muted | `GET /api/status`, `GET /api/alerts/history` (`ALERTS` range query, cached 60 s) |

The code status `ok` is shown as "valid" on screen. Data and CSV keep `ok`. CSV exports are English only: the headers are a fixed table in `monitor/app/exports.py`, and the `lang` parameter of older links is accepted and ignored. Campaign progress is a count of runs, not a result.

Field data comes from broker subscriptions, so it stops updating during any run. The page says so. Hub mode comes from the `arch` of the last power message, and fault.sh events from `agri/status/fieldfog`. The contract has no flow field, so "flow confirmation" is the `agri/actuator/n1` confirmation, whose `ts` is the moment flow started. The mWh figure on this page is the only value the panel integrates, is labelled indicative, and is not used by the analysis.

## Type system

One text family and one monospace family, both bundled from `@fontsource` under the SIL Open Font License 1.1 (`monitor/frontend/vendor-licenses/Overpass-OFL.txt`, `Overpass-Mono-OFL.txt`). Nothing loads from a CDN.

| Item | Rule |
|---|---|
| Families | Overpass for text, Overpass Mono for run ids, IP addresses, hashes, VM and job names |
| Weights | Overpass 400, 600, 800; Overpass Mono 400, 600. `styles.css` clears the Tailwind weight scale, so only `font-normal`, `font-semibold` and `font-extrabold` exist. Table headers are 600 |
| Sizes | Tokens in `styles.css`: `2xs` 11 px, `xs` 12, `sm` 14, `base` 15 (body), `lg` 18, `xl` 20, `2xl` 24, `3xl` 30, `title` 34 (page title from `sm` up), `mono` 0.92 em for Overpass Mono inside text |
| Subsets | latin and latin-ext, which hold ğ ü ş ı İ ö ç. `lang` is set from the saved language before the first render, so `uppercase` turns i into İ in Turkish |
| Numbers | `tnum` on the whole page, `.num` for tabular figures in tables and metrics |
| Charts | SVG text takes `--font-sans` from CSS, Recharts ticks the same family. uPlot draws on canvas with the page font and draws again once `document.fonts` is ready |
| Loading | `font-display: swap`; the build preloads Overpass 400 and 600 latin and latin-ext (`preloadFonts` in `vite.config.ts`) |
| Separator | U+2219 between items. Overpass draws U+00B7 with no advance width, so the next word touched it; a unit test keeps U+00B7 out of the code and the locales |

`src/lib/typography.test.ts` fails on another weight, an arbitrary size, another font file or U+00B7. `npm run test:e2e` (Playwright and axe-core, below) fails on any text whose computed family is not one of the two.

## Browser tests

`npm run test:e2e` in `monitor/frontend` starts `python -m dev.demo --scenario fog-run-faults --campaign` on port 8790 and opens every page (Overview in all four views, Resources, Run, Field, Infrastructure, Network, Alerts, Campaign, Comparison) in light and dark at 1440 and 390 px with Chrome. A page fails on a console error, an HTTP error, an axe-core `critical` or `serious` WCAG 2.2 AA violation, a fallback font, a wrong `lang` or U+00B7. `PYTHON` names the interpreter with the monitor requirements, `PW_CHANNEL` another browser channel, `E2E_SHOTS` a folder for full-page screenshots. Build the frontend first.

## Ranges, retention and history

| Range | Source | Step |
|---|---|---|
| 5 min to 7 days | Main Prometheus, raw | Grows with the range, about 300 to 800 points |
| 30 days | Main Prometheus, raw (its retention is 30 days) | Hours |
| 90 days, 1 year | `prometheus-lt`, 5 min summaries | 6 h, 1 day |

No query samples a point: rates use a window of at least one step, gauges are averaged over the step with a subquery, and the "Maximum" view takes the maximum over the step from a 15 s `irate` at 5 s resolution, so a 5 s spike stays visible in a 90 day chart (`prometheus/tests/lt_test.yml`). The database charts of the Field page return the average or maximum per bucket. A chart shows its source ("raw", "5 min summary", "database") and, when the range starts before the first sample, "No data before this date (first record: …)". Ranges of 30 days and more refresh at most every 5 minutes. Field energy is integrated for at most 30 days.

| Store | Keeps | Limit | Setting |
|---|---|---|---|
| Main Prometheus | All scrapes except `node_systemd_*` and `node_scrape_collector_*` of the `node` job (dropped with `metric_relabel_configs`; nothing reads them) | 30 days, 12 GB | `PROMETHEUS_RETENTION_TIME`, `PROMETHEUS_RETENTION_SIZE` |
| `prometheus-lt` | `agri_lt:*` recording rules of `prometheus/rules/lt.yml`, evaluated every 5 min on the main Prometheus and pulled through `/federate` | 400 days, 1 GB | `PROMETHEUS_LT_RETENTION_TIME`, `PROMETHEUS_LT_RETENTION_SIZE` |
| `monitor.db` | Field messages, results, commands, node status | 400 days | `RETENTION_DAYS` |

`prometheus/rules/lt.yml` holds an average and a maximum per VM for CPU, RAM, network sent and received, clock offset and frequency, disk and CPU steal, wan-a and wan-b bytes per direction, and firing alerts: 19 rules, about 230 series with 8 VMs. A year at one sample per 5 minutes is about 105,000 samples per series, under 0.1 GB. Alert rules stay on the main Prometheus only.

Daily growth after the drop is measured on Monitoring with `docker compose exec prometheus promtool tsdb list -r /prometheus`: compare the size of the 2 h blocks a few days after the restart (the compacted 6 h blocks follow).

## State files

`experiments/state/` is mounted read only at `/experiments/state`. Both files are written atomically. They must be readable by uid 10001, so the mode must allow others to read (0644).

`current.json`: `phase`, `run_id`, `family`, `condition` {`arch`, `profile`, `devices`, `outage_s`, `store_forward`}, `round`, `phase_started_at`, `phase_ends_at`, `done`, `total`, `eta_s`, `placement`, `profile`, `wan_state`, `updated_at`. Missing means idle.

`progress.json` (written by both orchestrators outside dry runs, atomically, at each phase change, operator prompt, run end and campaign stop, and every 10 s as a heartbeat): `format`, `target` (`virtual` or `field`), `run_id` (null between runs), `planned` (phase list), `meta` (the phases, status, error, gaps, warnings and check records of the running run, the same fields as its later `meta.json`), `operator` {`text`, `since`} or null, `last_error` {`kind` `campaign` or `interrupted`, `message`, `at`} or null (kept until the next run starts), `eta` {`phase_end`, `run_end`, `campaign_end`, `remaining_runs`, `ratio`}, `campaign` {`matrix`, `done`, `total`}, `updated_at`. `ratio` is the actual over the planned duration of the runs finished in this invocation; the campaign end is the planned time of the remaining runs times that ratio. A heartbeat of the running run keeps the state from counting as stale. A missing or broken file means older orchestrator: the panel shows the phase only. A write error is logged and never touches the run, its gaps or its `meta.json`.

`live.json`: `run_id`, `windows` [{`t`, `n_results`, `n_expected`, `p50_ms`, `p95_ms`, `queue_len`, `decision_cpu`}]. Any value except `t` may be null. A null latency draws a gap.

Run data is described in `experiments/README.md`, section "Run data layout". The panel reads `condition`, `status`, `error`, `gaps`, `clock_offset.max_abs_offset_ms`, `store_forward_check.ok`, `profile_check.status` (`pass`, `fail`; `skipped` or absent is shown as "–") and `phases`. `_attempts/` is ignored.

## Analysis output

`ANALYSIS_OUTPUT_DIR` holds one output, or one folder per output. Each output:

```
<output>/manifest.json
<output>/rq1_performance/panel_summary.json  and its CSV files
<output>/rq2_resilience/panel_summary.json   and its CSV files
<output>/rq3_cost_security/panel_summary.json and its CSV files
```

`<output>/<rq>/manifest.json` is accepted when the root file is absent. The panel shows scalar manifest fields as they are, and the item count of lists and objects. No output, no summary, or a summary that fails the schema is said in words and no chart is drawn. A chart without values shows a message. A required chart id that is absent is named on the page.

### panel_summary.json

The machine-readable schema is `monitor/app/panel_summary.schema.json` (JSON Schema draft-07). M6 should validate against it. Unknown fields are rejected.

The file must be byte-for-byte reproducible: `json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)` plus one newline, a stable order of arrays, no timestamps, rounded floats. It is listed in `manifest.json`.

| Field | Type | Meaning |
|---|---|---|
| `format` | 1 | |
| `rq` | string | The folder name |
| `charts` | list | |

Each chart:

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | `[a-z0-9_]+`, unique |
| `kind` | yes | `bar`, `line` or `table` |
| `title` | yes | {`en`, `tr`} |
| `source_csv` | yes | File name in the same folder, offered as the download |
| `note` | no | {`en`, `tr`}, shown under the title |
| `estimated` | no | `true` adds "tahmini" / "estimated" to the title |
| `x_axis`, `y_axis` | bar, line | {`label` {`en`, `tr`}, `unit`, `scale`: `linear`, `log`, `category`} |
| `series` | bar, line | [{`id`, `label` {`en`, `tr`}, `points`}] |
| `points` | | [{`x` number or string, `y` number or null, `low`, `high`}]. `low` and `high` are the confidence interval, absolute values, drawn as error bars |
| `markers` | no | [{`axis`: `x` or `y`, `value`, `series`, `limit`, `label`}], a line such as the scalability limit. `limit` names the threshold in `analysis/scalability_limits.json`. A value other than `primary` draws a dotted line |
| `shaded` | no | [{`from`, `to`, `label`}], a shaded x range such as an outage |
| `columns` | table | [{`key`, `label` {`en`, `tr`}}] |
| `rows` | table | [{key: string, number, boolean or null}]: KW, Dunn, ε², field F1, field F2 |

Required chart ids:

| Folder | Ids |
|---|---|
| `rq1_performance` | `rq1_latency_good`, `rq1_latency_rural`, `rq1_latency_poor` (p50, p95, p99 per architecture with CI), `rq1_scaling_p95`, `rq1_scaling_loss` (by device count, the limit under each threshold as markers), `rq1_scaling_limits_table` (primary and sensitivity limit side by side), `rq1_kruskal_table` (KW and ε²), `rq1_dunn_table` |
| `rq2_resilience` | `rq2_decisions_during_outage`, `rq2_lost_messages`, `rq2_recovery_time` (outage length × store-and-forward), `rq2_field_f2_table` |
| `rq3_cost_security` | `rq3b_compute_traffic_table` (RQ3b main table: inference time, decision service CPU and memory, traffic per architecture), `rq3b_compute_traffic_chart`, `rq3_inference_time`, `rq3_cloud_bytes_per_hour`, `rq3_cpu`, `rq3_memory` (series `edge`, `fog`, `cloud`, `load_generator`; `vsensors` is only in `load_generator`), `rq3_server_energy_estimated` (`estimated: true`; series `total`, `router`, `load_generator`, only `total` sums Edge, Fog and Cloud), `rq3_field_f1_table`, `rq3_anomaly_validity_table` (validity check, not a result: see `docs/anomaly-detection.md`) |

The loader is tested against a schema-valid fixture, `monitor/tests/fixtures/comparison_output`, which is not analysis output. The test with the real synthetic output of M6 comes with M6.

## Alerts

Rules are in `monitor/prometheus/rules/agri.yml`. There is no Alertmanager. The panel reads `/api/v1/alerts` and the `up` vector of every job, and `monitor/app/status.py` turns them into a state per VM, served by `GET /api/status`:

- VM health comes from the `node` target. The hub is `not_provisioned` while no hub target has ever been up, `unreachable` once it has been up and its `node` target is down, and `up` otherwise. "Ever up" is kept in the `panel_state` table and seeded once from `max_over_time(up{vm="hub"}[30d])`.
- Service state per target is `running`, `standby` (expected off), `down` (expected on but off) or `unknown` (its VM is down). Expected comes from the placement table in `monitor/app/topology.json`. Only `warmup`, `measure`, `outage`, `recovery`, `fleet_stop` and `drain` with a placement expect placement services; idle, other phases and a stale or unknown state expect none. `cadvisor` and the upstream-sync gateway are never expected. Hub services count only while the hub is up.
- Alerts are raised only for unexpected states: a VM down, an expected service down, a router profile that differs from the run's profile during a run, and every firing rule except `TargetDown` and `PlacementServiceDown`, which the model replaces. They are grouped by VM (by `target` for `FieldHeartbeatLost`), and each says why it matters. Expected offs show as standby. A hub that is not provisioned or unreachable is a state, not an alert, because it is off between field sessions. The standby count leaves out the services of a hub that is not provisioned; the notices show it on a line of its own. On Field the hub, tunnel, broker and nodewatch follow the same hub state: not provisioned is one neutral badge with a grey dashed tunnel, unreachable shows all three down with the tunnel broken, and up reports each target.

`/api/status` is cached on the server for one scrape interval and shared by every open tab. `monitor/app/topology.json` is generated from the inventory and the placement tables by `infra/prometheus/gen-targets.sh`; a test fails when it is out of date.

| Alert | Condition | Severity |
|---|---|---|
| `TargetDown` | `up == 0` for 30 s on `node`, `mosquitto-exporter`, `nodewatch` | warning |
| `PlacementServiceDown` | The same on `decision`, `gateway`, `vsensors`, `cadvisor` | info |
| `DiskAbove85` | Real file system above 85 % for 1 min | warning |
| `ClockOffsetHigh` | `abs(node_timex_offset_seconds)` above 1 ms for 30 s, outside measure | warning |
| `ClockOffsetHighDuringMeasure` | The same in `agri_run_phase{phase="measure"}` | critical |
| `BrokerDown` | Fog or Cloud exporter down, or `broker_bytes_sent` unchanged for 1 min, for 30 s | critical |
| `QueueGrowingWithWanUp` | `deriv(sf_queue_length[1m]) > 0` with `sf_link_up == 1`, for 2 min | warning |
| `NoResultsDuringMeasure` | No increase of `agri_run_results_total` in 60 s, with `measure` active now and 55 s ago | critical |
| `CpuStealHigh` | `mode="steal"` above 5 % for 1 min | warning |
| `FieldHeartbeatLost` | `nodewatch_node_up == 0` for 15 s | warning |

- `decision`, `gateway` and `vsensors` targets are normally down on VMs where the placement does not run them, and `cadvisor` outside the `metrics` profile. A separate `info` alert keeps them from reading as faults.
- The exporters start with the `metrics` profile, so `BrokerDown` also fires when that profile is off.
- The sfqueue has no WAN metric. `sf_link_up` is 1 when the broker link of that service is up, which is what the queue depends on.
- `agri_run_phase{phase}` and `agri_run_results_total` are written by the orchestrator through the textfile collector. `nodewatch_node_up{target}` comes from `services/nodewatch`.

`promtool test rules` runs `monitor/prometheus/tests/agri_test.yml`. In CI `REQUIRE_PROMTOOL=1` makes its absence a failure; elsewhere the test is skipped with the reason.

## Field access

The hub joins the WireGuard of the access VM as a client. The panel and Prometheus on Monitoring reach it through the tunnel.

```
Monitoring 10.20.0.10 -> static route 10.30.0.0/24 via 10.20.0.5 -> access VM, ufw route allow -> wg0 -> hub 10.30.0.2
```

| Layer | Rule | Where |
|---|---|---|
| Hub client | `AllowedIPs` only 10.30.0.0/24 and 10.20.0.0/24, keepalive on, default route not in the tunnel. The hub MQTT uplink uses the public NSX address, outside the tunnel | `infra/access/hub.conf.example` |
| Monitoring | Persistent route 10.30.0.0/24 via 10.20.0.5 | `infra/netplan/templates/_mgmt.tmpl`, from `add_routes` in the inventory code |
| Access VM | Forwards from Monitoring to the hub VPN address only: 22, 1883, 9100, 9108, 9110, 9111, 9112, 9234. Everything else stays `deny routed`, including other VPN clients. From the hub address only `ESTABLISHED,RELATED` passes, plus UDP 123 to Monitoring for chrony, so the hub can open no other connection into mgmt-net or to the access VM | `infra/access/forward-hub.sh` |
| Source address | `setup-access.sh` masquerades only `-s 10.30.0.0/24 -o <mgmt>`. Monitoring to hub leaves through `wg0`, so no rule rewrites it, and replies follow conntrack. `forward-hub.sh` refuses to run when a NAT rule leaves through `wg0` | `infra/access/wg0.conf.example` |
| Hub ufw | Those ports only from the Monitoring address on `wg0` | `infra/firewall-role.sh hub` |
| Hub Docker | Published ports bypass ufw. DOCKER-USER drops the VPN-address ports unless they come in on `wg0` from Monitoring, and 1883, 8883 on the field address unless they come from the field network. Rules match the address before DNAT, because 1883 exists on both | `infra/firewall-role.sh hub` |
| Hub broker | Host port 1883 on the VPN address is container listener 1884, with its own password and ACL files: only user `monitor`, read only | `broker/hub/mosquitto.conf` |
| Prometheus | Targets `10.30.0.2:<port>`, labels `vm="hub"`, `role="hub"`, from `field_hub` in `infra/inventory.yml` | `infra/prometheus/targets/` |

Panel settings: `HUB_MQTT_HOST=10.30.0.2`, `HUB_MQTT_PORT=1883`, `HUB_MQTT_USER=monitor`, `HUB_MQTT_PASSWORD`, `HUB_MQTT_TLS=off`.

The hub is off most of the time, so `TargetDown` fires in Prometheus for its `node`, `mosquitto-exporter` and `nodewatch` targets while it is off. The panel shows the hub as not provisioned or unreachable instead of an alert. To remove the targets, set `field_hub.vpn_ip` to null and run `infra/prometheus/gen-targets.sh`. The virtual orchestrator ignores series with `vm="hub"`.

### Non-interference in field runs

The field orchestrator runs on Monitoring and reaches the hub over SSH through the tunnel. The panel reads `current.json` on the same VM, so the state file works as in the virtual campaign.

| Step | How |
|---|---|
| Closing | The orchestrator writes `current.json` to `paths.monitoring_state_dir` on Monitoring, atomically, at every phase change |
| Check | Before warm-up ends it runs `curl` against `127.0.0.1:8081/api/internal/broker-state`. `hub` must be in the answer and false. Any open connection, an unreachable panel or an answer without `hub` makes the run `invalid`. An empty `panel_internal_url` records `skipped` |
| No live file | `live.json` is not written, and `updated_at` changes only at a phase change. A phase with a planned end counts as stale only `STATE_STALE_S` after that end. A phase without one has its own limit, `PHASE_STALE_S` in `monitor/app/runstate.py`: the command timeouts and fixed waits of the orchestrator plus 60 s, for example `capture` 210 s (30 s settle and two `node-config.sh` calls of up to 60 s), `services` 840 s (four VMs at up to 180 s), `firmware` 3600 s (operator). `python dev/phase_durations.py <data>` prints the median and longest duration of each phase from the run `meta.json` files and marks a phase that ran past its limit. Stale keeps the connections closed |
| Other campaign | A field campaign refuses to start when `current.json` shows a run that is not in its plan, because the two would overwrite the state file |

If the tunnel is down when a run starts, the commands on the hub fail, so the run is `failed`.

The rule covers F2 as well as F1: the panel closes on any phase that is not `idle`.
