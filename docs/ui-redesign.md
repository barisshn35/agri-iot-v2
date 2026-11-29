# Monitor panel redesign

Plan for rebuilding the monitor panel (`agri-monitor-monitor-1` on the Monitoring VM, behind Nginx, external `https://195.155.128.158:9443/`). Status: draft for approval, no code yet.

## 1. Current state

### Stack

| Part | Today |
|---|---|
| Backend | FastAPI, `uvicorn --factory app.main:app_factory`, port 8080 behind Nginx; SQLite for MQTT ingest and users (`monitor/app/`) |
| Internal listener | stdlib `ThreadingHTTPServer`, `GET /api/internal/broker-state`, port 8081, published on `127.0.0.1:8081` only (`monitor/app/internal.py`) |
| Frontend | React 19, Vite 8, Tailwind 4, Recharts 3, uPlot 1.6, Overpass and Overpass Mono from `@fontsource` (bundled, no CDN, OFL 1.1, see the type system in `docs/monitoring.md`). Built into `monitor/app/static` by the `ui` stage of `monitor/Dockerfile` |
| Routing | Hash routes `#/overview`, `#/live`, `#/campaign`, `#/compare`, `#/field`, `#/infra`; `/login` is a path |
| Polling | One global tick (default 10 s, user-selectable), paused while the tab is hidden; every `useApi` call refetches on the tick |
| Theme | system, light, dark; CSS variables in `styles.css`, mapped to Tailwind with `@theme inline` |
| Language | Turkish and English (`monitor/locales/{en,tr}.json`), enforced by `tests/test_i18n.py` |
| Tests | About 199 pytest functions in `monitor/tests`, promtool tests for `monitor/prometheus/rules/agri.yml`; frontend has lint, typecheck and build only, no test runner |
| CI | `.github/workflows/ci.yml`: `python tools/run_tests.py` (all packages, promtool required), compose config, frontend `npm ci && lint && typecheck && build`, firmware |

### Pages and data sources

| Page | Shows | Endpoints | Source |
|---|---|---|---|
| Overview | Alert band, run state note, WAN, profile, placement, phase, card topology (edge, fog, router, cloud, then monitoring, access, hub) | `/api/overview`, `/api/run/current`, `/api/alerts` | Prometheus `up{job=~"node\|nodewatch"}`, `/api/v1/alerts`, `current.json` |
| Live run | Run facts, five charts (latency p50/p95, decisions, missing, queue, CPU) with outage bands | `/api/run/current`, `/api/run/live` | `current.json`, `live.json` |
| Campaign | Progress per family and round, filtered runs table, CSV | `/api/campaign`, `/api/campaign/runs.csv` | `RUN_DATA_DIR/*/meta.json`, `campaign.json` |
| Comparison | RQ1 to RQ3 analysis charts and tables, CSV | `/api/comparison*` | `ANALYSIS_OUTPUT_DIR` |
| Field | N1, N2 and hub cards, event timeline, N1 status, sensor charts, INA219 power, CSV exports | `/api/field/*`, `/api/export/*.csv` | SQLite filled from MQTT while idle |
| Infra | VM table, VM series, Prometheus targets, VM health, brokers, containers, ingest status | `/api/vms`, `/api/vm/series`, `/api/targets`, `/api/brokers`, `/api/containers`, `/api/ingest/status` | Prometheus, SQLite |
| Login | Form, lockout countdown | `POST /login` | SQLite |

### Prometheus queries

19 fixed query strings in `monitor/app/prom.py`, plus the `/api/v1/alerts` call. Nothing is cached; every request queries Prometheus. One open Infra tab costs 18 calls per tick (`/api/vms` 8, `/api/vm/series` 1, `/api/targets` 2, `/api/containers` 2, `/api/brokers` 5); Overview costs 2 (`/api/overview` 1, `/api/alerts` 1).

### Alert logic

All alerts are Prometheus rules (`monitor/prometheus/rules/agri.yml`). The backend passes `/api/v1/alerts` through; the frontend translates and colours them. There is no notion of expected versus unexpected down.

In Idle the panel shows 15 alerts, all expected:

| Rule | Severity | Targets |
|---|---|---|
| `PlacementServiceDown` (`up{job=~"decision\|gateway\|vsensors\|cadvisor"} == 0`) | info | decision on fog, cloud, edge1, edge2; gateway on fog, edge1, edge2; vsensors on edge1, edge2 |
| `TargetDown` and `PlacementServiceDown` for the hub | warning, info | the six `10.30.0.2` targets: node, cadvisor, mosquitto-exporter, decision, gateway, nodewatch |

Targets come from `infra/inventory.yml` through `infra/agri_infra/promsd.py` into `infra/prometheus/targets/*.json`, with labels `vm` and `role`. Which services a placement runs is in `infra/compose/placement.tsv` and `placement-sync.tsv`; the panel image contains neither file nor the inventory.

### MQTT and non-interference

`BrokerGate.poll()` (`monitor/app/mqtt_client.py:92`) runs every 2 s: open subscriptions to fog, cloud and hub only when the phase is `idle`, close them in any other phase, including `unknown`. `GET 127.0.0.1:8081/api/internal/broker-state` returns `{"connected": bool, "brokers": {"fog": bool, "cloud": bool, "hub": bool}}`. The orchestrators (`experiments/agri_exp/orchestrator.py:448`, `field_orchestrator.py:458`) read it near the end of warmup and fail the run if anything is connected or the endpoint is unreachable.

## 2. Constraints kept unchanged

- `127.0.0.1:8081/api/internal/broker-state` shape and port, `GET /healthz`.
- Broker gate: closed in every non-idle phase, reopened in idle. Every new subscription goes through the same gate; tests prove it stays closed in warmup, measure, outage, recovery and drain.
- Nginx ports (80 and 443 on the VM, 8080 and 8443 in the container, external 9443), certificate paths, compose project and service names (`monitor`, `prometheus`, `nginx`), every `.env` key, every Prometheus job name and every existing rule.
- No external resource at runtime: no CDN, fonts stay bundled.
- No more Prometheus load than today (section 6).

Nothing in this plan requires changing any of the above. Optional items that would touch something outside `monitor/` are marked as such and are not done without approval.

## 3. Page mapping

| Old | New | Change |
|---|---|---|
| Overview | Overview | Phase, placement, profile, active run, campaign progress, unexpected alerts grouped by VM, 3D topology with 2D and table views |
| Live run | Run | Run name, matrix, n/N, phase timeline (warmup, measure, outage, recovery, drain), remaining time, message rate, decision latency p50/p95, store-and-forward queue depth, anomaly coverage, outage markers. Header "Indicative values, not results" |
| Infra (VMs, health, containers, brokers) | Infrastructure | VM CPU, RAM, disk, network; cAdvisor containers; clock offset and frequency per VM; brokers; ingest status |
| Infra (targets table) | Infrastructure and Alerts | Targets table classified with the state model (up, standby, down) |
| none | Network | Router profile, wan-a and wan-b counters and bytes per second, profile validation |
| Field | Field | Hub and ESP32 N1 field and N2 climate by the message contract, last message age, RSSI, two soil moistures, DS18B20, BME280, BH1750, flow, pump, INA219, sensor faults, hub broker, tunnel. Missing values "—" |
| none | Alerts | Active alerts and the last 24 hours |
| Campaign | Campaign | Kept as a secondary page, restyled. Progress also on Overview and Run |
| Comparison | Comparison | Kept as a secondary page, restyled |
| Login | Login | Restyled |

## 4. State model (`fix/panel-state-model`)

A pure module `monitor/app/status.py` turns its inputs into a per-VM view. Inputs: the Prometheus `up` vector with `job`, `vm`, `role`; `current.json` (phase, placement, profile, wan_state, stale); the topology file (section 5); hub history; firing rule alerts.

Three layers:

1. VM health from the `node` target: `up`, `down`, or for the hub one of `not_provisioned`, `unreachable`, `up`.
2. Service state per VM and job: `running`, `standby` (expected off), `down` (expected on but off), `unexpected` (on but not expected). Expected comes from the placement table for the active placement; in idle and in every non-run phase all decision, gateway and vsensors targets are standby.
3. Hub: `not_provisioned` while the inventory has `vpn_ip` but no hub target has ever been up; `unreachable` once it has been up and the node target is down; `up` otherwise. "Ever up" is kept in a small SQLite table on the existing `monitor-data` volume and seeded on first start from one Prometheus query `max_over_time(up{vm="hub"}[30d])`.

Panel alerts are raised only for unexpected states: a placement service down during a run, a node down, a broker disconnect (`BrokerDown`), clock offset above threshold (`ClockOffsetHigh*`), profile mismatch (the run's `profile_check.status == "fail"`), heartbeat lost (`FieldHeartbeatLost`). Expected offs show as grey "standby" and never as alerts. Alerts are grouped by VM and each says what is down and why it matters.

The Prometheus rules stay as they are; `PlacementServiceDown` and the hub's `TargetDown` are folded into the model instead of being shown raw.

Unit tests, one per case: Idle shows everything standby and no alert; fog run with fog decision down raises one alert; edge placement with cloud decision down raises none; node down; hub not provisioned; hub up and then unreachable.

## 5. 3D topology (`feat/panel-topology-3d`)

### Scene data

A generator next to `promsd.py` (`infra/agri_infra/panelsd.py`, run by the same `gen-targets.sh`) writes `monitor/app/topology.json` from `infra/inventory.yml`, `placement.tsv` and `placement-sync.tsv`. It lists nodes (edge1, edge2, fog, router, cloud, monitoring, access, hub, N1, N2), links (field-net, wan-a, wan-b, mgmt-net dimmed, WireGuard hub to access, field Wi-Fi), layer planes (field, edge, fog, WAN, cloud, management) and the placement table. It lands inside the existing build context, so `Dockerfile.dockerignore` does not change. A test in `infra/tests` fails when the committed file is out of date, and `monitor/tests` cover building the scene from it. N1 and N2 are not in the inventory today; they come from `docs/field-system.md` and `NODEWATCH_TARGETS`, added as a `field_nodes` entry to `inventory.yml`.

### Rendering

- three.js 0.187.0 from npm, exact version in `package.json` and `package-lock.json`, bundled by Vite (no CDN), MIT licence in `monitor/frontend/vendor-licenses/three.LICENSE`. The 3D chunk (`Topology3D`, three.js and `OrbitControls`) is 573 kB, 142 kB gzip, loaded by dynamic import only when the 3D view opens; Map, Layers and Table never load it.
- Layers are floors in a rising staircase (field lowest, cloud highest, management below), each a translucent plane; stations sit on their floor in inventory order. Scene data comes from `topology.json` through `lib/scene3d.ts`, tested in `scene3d.test.ts`.
- Camera changes are a critically damped spring from the current camera position and target, cancelled as soon as the user drags; with reduced motion or in screenshot mode the camera jumps.
- Node colour is VM health. Badges show service state with colour, icon and label. Particle flow per link is proportional to Prometheus counter rates and absent in idle. The active decision node is highlighted. During an outage wan-a and wan-b are drawn broken. The WAN label shows the netem profile.
- Orbit, zoom and three fixed cameras (front, top, isometric). Clicking a node opens a side panel: services, CPU and RAM, clock offset, last message.
- 2D (SVG from the same scene data, no library) and table views one click away; keyboard navigation over nodes.
- Rendering stops while the tab is hidden; animation is off with `prefers-reduced-motion`; target 60 fps.
- WebGL context failure falls back to 2D, with a test.
- Screenshot mode: fixed isometric camera, no animation, 2D selectable.

## 6. Prometheus load

Today: 19 query strings, no cache, 18 calls per tick on Infra.

Planned:

- One aggregate endpoint `/api/status` for Overview and topology, cached on the server for one scrape interval (5 s), shared by every open tab. Per refresh: `up` for all jobs, alerts, three rate queries for particles (broker messages, gateway routed, WAN bytes). The hub history query runs once at start.
- New strings: WAN bytes rate (`agri_wan_*_bytes_total`), clock frequency (`node_timex_frequency_adjustment_ratio`), decision latency p50 and p95 (`decision_latency_seconds`), store-and-forward queue (`sf_queue_length`), message rate (`decision_messages_total`), gateway routed rate, anomaly counters, `ALERTS` history for 24 hours, hub history. About 10 new strings, about 29 in total.
- Infra endpoints get the same short server cache. With one tab per page the calls per tick stay at or below today's; with several tabs they drop.
- Run page latency and queue stay on `live.json` as today; Prometheus adds only message rate and anomaly counters.

## 7. Field page (`feat/panel-field-run`)

Fields follow `docs/message-contract.md` and the schemas in `services/common/agri_common/schemas/`:

| Node | Fields |
|---|---|
| N1 field | `soil_moisture`, `soil_moisture_30` (%), `soil_temp_c` (DS18B20, °C), pump from `agri/actuator/n1` (`action`, `decision_ms`), flow confirmation from the actuator message time, INA219 `current_ma`, `voltage_v`, `power_mw`, `tls`, heartbeat `wifi_rssi`, `uptime_s`, `buffer_len`, `sensor_faults` |
| N2 climate | `temp_c`, `humidity`, `pressure_hpa` (BME280), `lux` (BH1750), `rain`, heartbeat fields, `sensor_faults` |
| Hub | mode from the last power message `arch`, WAN state, broker from the hub `mosquitto-exporter` target and `broker_clients_connected`, tunnel from the hub targets over `10.30.0.2`, `nodewatch_link_up`, fault events |

Last message age comes from arrival time, and during a run from `nodewatch_last_seen_timestamp_seconds`, because the broker gate keeps the SQLite ingest closed outside idle. The contract has no flow sensor, hub broker or tunnel field; these are derived as listed, and anything absent shows "—", never an error. Fixtures cover two live nodes, missing fields, faults and extreme values.

## 8. Design

- One design system in CSS variables: colour, type scale, spacing, radius, elevation, status colours with icon and label, used by DOM, uPlot, Recharts and the 3D scene. Light and dark, including the scene.
- UI stays bilingual, Turkish and English, with English as the default for a new browser. Every new key goes into both `en.json` and `tr.json` and `test_i18n.py` keeps enforcing parity. CSV exports become English only: their headers move out of the locale files into a fixed English table in the backend, and the `lang` query parameter of the export routes is accepted and ignored so existing links keep working.
- Screenshot mode by URL, for example `#/overview?screenshot=1&view=layers`: navigation and time controls hidden, no animation; `view` is `map`, `layers` or `table` (later `3d`). The theme follows the browser, and `monitor/dev/screenshots.py` forces light or dark and a 1600 px window.
- Same stack. One addition, approved: Vitest with jsdom as exact-pinned dev dependencies, an `npm test` script and a step in the `frontend` CI job, for the WebGL fallback and scene-building tests.

## 9. Demo mode and tests

There is no live VM, broker or SSH in development. `python -m dev.demo --scenario <name>` (from `monitor/`) serves the scenario's Prometheus answers (`up`, hub history, alerts; other queries fall through to `fake_prom.py`), keeps `current.json` fresh and starts uvicorn on `127.0.0.1:8780` with every broker off. Later PRs add `live.json` and field messages seeded through the real `Ingestor`. The responses are synthetic but match the real query shapes.

Scenarios in PR 1: `idle` (hub not provisioned), `fog-run`, `fog-run-faults`, `hub-unreachable`; later `cloud-outage-run` and `field-two-nodes`. Each scenario carries its expected state and `tests/test_demo.py` checks it.

Every PR runs `python tools/run_tests.py monitor` (with promtool when available), `python tools/run_tests.py infra` where infra changes, and `npm run lint`, `typecheck`, `build`, plus `npm test` once added. Screenshots are taken from the demo with `monitor/dev/screenshots.py` (headless Chrome), light and dark, at least Overview, Run and Field once they exist, and committed under `docs/ui/screenshots/<branch>/` as PNG at 1600 px width.

## 10. Skills used

| Skill | Where |
|---|---|
| impeccable | design system, tokens, page polish (PR 4, parts of PR 2) |
| dataviz | Run, Infrastructure, Network, Field charts and stat tiles |
| threejs-webgl, web3d-integration-patterns | 3D scene, React lifecycle, WebGL fallback, hidden-tab pause (PR 3) |
| animation-performance | 60 fps target, particles (PR 3) |
| apple-design | only the 3D camera transitions, the node side panel and the layer planes (PR 3) |
| accessibility-review | keyboard, contrast, status badges (PR 3, PR 4) |
| break-ui | Field and Run with worst-case fixtures (PR 2) |
| in-app browser, run | demo mode and screenshots (every PR) |
| superpowers | worktrees, TDD, verification, review, per-PR plans |

## 11. Visual direction

The user asked for a complete replacement of the old look and chose, from four sketched directions, the Transit Diagram world fused with the Extension Bulletin's phase calendar:

- Networks are lines with fixed colours (field-net green, wan-a orange, wan-b blue, WireGuard violet, mgmt-net grey dashed), VMs are stations, the active placement is the line in service; a closed station is a red mark, the unprovisioned hub a dashed planned station.
- The run's phases are a calendar strip: proportional blocks, a now tick, remaining time.
- The topology has four views switchable in one click: Map (2D transit diagram), Layers (bulletin layer lanes, the active placement lane lifted, standby a ply lower), 3D, Table.
- State is always colour, glyph and word. Light and dark.

The direction contract is in `.impeccable/surfaces/monitor-frontend.md`, product facts in `PRODUCT.md`, and `DESIGN.md` is written from the built system at the end.

## 12. PR plan

The design system now comes before the pages, so that Field and Run are built once in the new look.

| Order | Branch | Scope | Deploy |
|---|---|---|---|
| 1 | `fix/panel-state-model` | `status.py`, `topology.json` and its generator, hub history table, `/api/status` with cache, Overview on the state model, demo mode (`idle`, `fog-run`, `fog-run-faults`, `hub-unreachable`), screenshot script, this document | `git pull` on the Monitoring VM, `docker compose up -d --build monitor` |
| 2 | `feat/panel-design-system` | New shell, tokens, type, light and dark, phase calendar, Overview with Map, Layers and Table views and service notices, Vitest | same, monitor image rebuild |
| 3 | `feat/panel-field-run` | Field and Run pages in the new design, demo scenarios `cloud-outage-run` and `field-two-nodes`. Needed before the 5 December pilot | same |
| 4 | `feat/panel-topology-3d` | three.js 3D view, cameras, side panel, particles, screenshot mode, WebGL fallback | same |
| 5 | `feat/panel-redesign` | Infrastructure, Network, Alerts, Campaign, Comparison and Login in the new design, accessibility pass, DESIGN.md | same |
| 6 | `feat/panel-resources` | Resources page with live server cards (`/api/resources`), leaf mark on the top bar, sign-in page and favicon | same, monitor image rebuild |
| side | `feat/router-profile-metric` | `agri_router_profile_info{profile}` from `router/traffic-counters.sh`, before PR 5 | `git pull` and `setup-router.sh` on the router VM |

No PR changes Prometheus, Nginx or compose, so only the `monitor` image is rebuilt. If `topology.json` changes, `infra/prometheus/gen-targets.sh` is rerun before the build.

## 13. Decisions

- D1, language: bilingual stays mandatory; CSV exports are English only (section 8).
- D2, frontend tests: Vitest and jsdom approved (section 8).
- D3, screenshots: committed under `docs/ui/screenshots/<branch>/`.
- D4, live profile check: open. The router keeps the active netem profile only in `/var/lib/agri-router/profile`, so Prometheus cannot see it and a live profile mismatch is not detectable; only the per-run `profile_check` after collection is. Proposal: `router/traffic-counters.sh export`, which already writes `agri_router.prom` for the router's node exporter, also writes `agri_router_profile_info{profile="<name>"} 1` from that file. Scraped by the existing `node` job, no new job or port. The panel compares it with the `profile` in `current.json` and raises a mismatch during a run. Changes outside `monitor/`: `router/traffic-counters.sh` and its tests; deploy needs `git pull` and `setup-router.sh` on the router VM.
