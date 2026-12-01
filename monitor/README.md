# monitor

Login-protected observation layer for the edge, fog and cloud experiment on the Monitoring VM: FastAPI with SQLite, a React and TypeScript interface in Turkish and English, Prometheus with alert rules, and Nginx in front with TLS. Pages, data sources, non-interference rules, file schemas and alerts are in `docs/monitoring.md`.

The panel does not interfere with a measurement and computes no results. During any run it holds no broker connection. It has no write API other than login and logout.

```
Internet 195.155.128.158:9443 -> NSX DNAT -> Monitoring VM 10.20.0.10:443
  nginx       TLS, HSTS, login rate limit, 80 to 443
  monitor     FastAPI, SQLite, static interface
              -> Prometheus API, fixed queries only
              -> Fog 10.20.0.12:1884 and Cloud 10.20.0.11:8883, read only, while idle only
              <- experiments/state, run data, analysis output, read only
              <- 127.0.0.1:8081 internal broker state for the orchestrator
  prometheus  file_sd targets from infra/prometheus/targets, rules from prometheus/rules
```

The orchestrator on the same VM reads Prometheus at `127.0.0.1:9090` and the broker state at `127.0.0.1:8081`.

## Setup on the Monitoring VM

Run from `monitor/` in a checkout of the repository. The build context is the repository root, because the image includes `services/common`.

1. `cp .env.example .env`, then fill the empty values. Generate the secret with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
2. Create the `monitor` broker users on Fog and Cloud with `broker/add-user.sh`, and put their passwords in `.env`.
3. `install -D -m 0644 <project ca.crt> certs/mqtt/mqtt-ca.crt`. Only the public CA certificate goes here.
4. `./gen-cert.sh monitor.example.org [public-ip]` for a self-signed certificate, or copy a real one to `certs/fullchain.pem` and `certs/privkey.pem`. The key must be readable by gid 101.
5. Generate the Prometheus targets with `infra/prometheus/gen-targets.sh`.
6. `mkdir -p ../experiments/state ../experiments/data ../analysis/out`, so Docker does not create them as root. The orchestrator must be able to write the first two.
7. `docker compose up -d --build`
8. First user: `docker compose exec monitor python adduser.py <username>`

The password is asked twice and is never an argument. It has at least 12 characters and is stored with scrypt. `--list` and `--delete <username>` manage users. A changed password ends the sessions of that user.

NSX-T: DNAT 195.155.128.158:9443 to 10.20.0.10:443, as in `docs/testbed.md`. External 443 belongs to another server, so the panel address is `https://195.155.128.158:9443/`.

## Ports

| Port | Bound to | Purpose |
|---|---|---|
| 443, 80 | VM | Nginx. 80 only redirects to 443 |
| 9090 | `127.0.0.1` | Prometheus, for the orchestrator and an SSH tunnel |
| 8081 | `127.0.0.1` | Internal `GET /api/internal/broker-state`, no login, for the orchestrator. Nginx does not proxy it |
| 8080 | backend network | Panel behind Nginx, not published |

The panel connects out to Fog 1884 and Cloud 8883, and Prometheus to the metrics ports in `docs/architecture.md`.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `SESSION_SECRET` | required | At least 32 characters; the panel refuses to start without it |
| `FOG_MQTT_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_TLS`, `_CA_FILE` | off, 1883, TLS off | Fog broker. Empty host means no subscription; the deployment value is `10.20.0.12:1884` |
| `CLOUD_MQTT_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_TLS`, `_CA_FILE` | off, 8883, TLS on | Cloud broker |
| `HUB_MQTT_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_TLS`, `_CA_FILE` | off, 1883, TLS off | Hub broker, for the M7 path. Empty means off |
| `EXPERIMENT_STATE_DIR`, `RUN_DATA_DIR`, `ANALYSIS_OUTPUT_DIR` | `/experiments/state`, `/experiments/data`, `/analysis` | Set by compose, read only |
| `EXPERIMENT_STATE_HOST_DIR`, `RUN_DATA_HOST_DIR`, `ANALYSIS_OUTPUT_HOST_DIR` | `../experiments/state`, `../experiments/data`, `../analysis/out` | Host folders of those mounts |
| `STATE_POLL_S`, `STATE_STALE_S` | 2, 30 | State file poll, and age at which a running state counts as stale; a phase with a planned end counts only once that end is `STATE_STALE_S` past |
| `INTERNAL_BIND`, `INTERNAL_PORT` | `0.0.0.0`, 8081 | Internal listener inside the container. Port 0 turns it off |
| `MQTT_KEEPALIVE_S` | 15 | Shared keepalive |
| `PROMETHEUS_URL` | `http://prometheus:9090` | Set by compose |
| `PROMETHEUS_TARGETS_DIR` | `../infra/prometheus/targets` | Host folder mounted read only at `/etc/prometheus/targets` |
| `SCRAPE_INTERVAL` | 5 | Seconds; the lower limit of a chart step, and the base of the rate window |
| `DB_PATH` | `monitor.db`, `/data/monitor.db` in the image | SQLite file |
| `RETENTION_DAYS` | 400 | Older rows are removed at start and once a day |
| `PROMETHEUS_LT_URL` | empty | Long-term Prometheus for the 90 day and 1 year ranges, `http://prometheus-lt:9090` in compose |
| `PROMETHEUS_RETENTION_TIME`, `PROMETHEUS_RETENTION_SIZE` | `30d`, `12GB` | Main Prometheus, read by compose |
| `PROMETHEUS_LT_RETENTION_TIME`, `PROMETHEUS_LT_RETENTION_SIZE` | `400d`, `1GB` | `prometheus-lt`, read by compose |
| `STALE_AFTER` | 60 | Seconds until a device or node is marked stale |
| `FUTURE_TS_TOLERANCE` | 300 | Newer timestamps are rejected |
| `SESSION_HOURS` | 8 | Session length |
| `LOCKOUT_ATTEMPTS`, `LOCKOUT_SECONDS` | 5, 300 | Failed logins per address |
| `ENERGY_MAX_GAP` | 120 | Longer gaps between power samples are not integrated |
| `COOKIE_SECURE` | on | Off only for local http |
| `STATIC_DIR`, `LOCALES_DIR` | inside the image | For development |

Invalid values stop the panel. Flags accept `on|off|true|false|1|0|yes|no`, and a typing error never falls back to plain text.

## Messages

The panel validates every message with `agri_common.schema`; there is no second schema copy. While idle it subscribes at QoS 1 to `agri/{sensors,actuator,anomaly,power,status,results,cmd}/+` on each configured broker, with client ids `monitor-fog`, `monitor-cloud` and `monitor-hub`.

- Each broker has its own client, thread and back-off, so one broker being down does not stop the other.
- Clean sessions: the broker under measurement holds no queue for the panel while the panel is away. Data from that time is missing from the panel. The orchestrator, not the panel, collects the experiment results.
- A repeat is dropped by `(device_id, msg_id)`, for results by `msg_id`, for status by `(node, ts, event, target)`. A message from both brokers is stored once, with the broker that delivered it first.
- Rejected, and counted by reason: `bad_topic`, `too_large`, `bad_json`, `not_object`, `missing_field`, `unknown_field`, `bad_field`, `id_mismatch`, `future_ts`. Old timestamps are never rejected, because store-and-forward replays them.
- `agri/cmd/+` reaches the panel only if the `monitor` ACL role can read it. Without that the commands table stays empty and the command count is hidden.

With `HUB_MQTT_HOST=10.30.0.2`, port 1883, user `monitor`, TLS off (the tunnel encrypts it), the panel reads the hub broker through the access VM while idle. Without it, field data that stays on the hub in `edge` and `fog` mode does not appear here. See `docs/monitoring.md`, section "Field access".

## CSV export

Login required. `/api/export/{results,sensors,events,commands,anomalies,power,status}.csv`, `/api/campaign/runs.csv` (filters: `matrix`, `status`, `family`, `arch`, `profile`), and the source file of each comparison chart through `/api/comparison/csv`. Parameters: `range`, `arch`, `device` (repeatable), `lang=tr|en`. Only the header row is translated. Values stay as codes, decimals use a point, and time columns come as epoch and ISO 8601 UTC. Formula-like text is neutralised.

## Interface

Strings live in `locales/{tr,en}.json`. Tests check that both have the same keys and placeholders, that every key the code uses exists, that none is stale, and that JSX holds no fixed text. Fonts and scripts are bundled, and the content security policy is `default-src 'self'`.

The chart step is range divided by chart width, rounded to a nice value and at least the scrape interval. The rate window is `max(step + scrape, 4 x scrape)`. A broken line means no data; joined points mean sparse data.

Charts: Recharts 3.10.1, pinned, draws the live run and the comparison, because it has error bars, reference lines and shaded ranges, works with the content security policy and handles these small data sets. The metric and field time series stay on uPlot 1.6.32: they can hold thousands of points on a canvas, and the null-gap behaviour and valve lanes already exist there. Moving them to SVG would cost render time and bring no gain, so the two libraries stay side by side.

## Prometheus

`prometheus/prometheus.yml` has one job per file in `/etc/prometheus/targets/<job>.json`: `node` (5 s), `cadvisor` (10 s, only CPU and working set), `mosquitto-exporter`, `decision`, `gateway`, `vsensors`, `nodewatch` (10 s). Targets carry the labels `vm` and `role`. Changes are picked up without a restart. The folder is mounted, not the files, because the generator replaces them atomically.

## Security

All containers run as non-root (`monitor` 10001, `prometheus` 65534, `nginx-unprivileged` 101), with a read-only root file system, no capabilities and `no-new-privileges`. Sessions are signed cookies: `Secure`, `HttpOnly`, `SameSite=Strict`. Five failed logins lock the address for 5 minutes, and Nginx limits `POST /login` to 10 per minute. An unknown user costs the same scrypt work as a wrong password. `/docs` and `/openapi.json` are off. PromQL is a fixed list; only an integer rate window computed on the server is substituted.

## Development without Docker

```
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
cd frontend; npm ci; npm run lint; npm run typecheck; npm run build; cd ..
.venv\Scripts\python dev\fake_prom.py --port 9090
.venv\Scripts\python dev\fake_field.py --db monitor.db --backfill 6h --live
.venv\Scripts\python dev\fake_campaign.py --root devdata --mode running
$env:SESSION_SECRET = "<at least 32 characters>"; $env:PROMETHEUS_URL = "http://127.0.0.1:9090"; $env:COOKIE_SECURE = "off"; $env:DB_PATH = "monitor.db"; $env:EXPERIMENT_STATE_DIR = "devdata\state"; $env:RUN_DATA_DIR = "devdata\data"; $env:ANALYSIS_OUTPUT_DIR = "devdata\analysis"; $env:INTERNAL_BIND = "127.0.0.1"; $env:PYTHONPATH = "..\services\common"
.venv\Scripts\python adduser.py demo
.venv\Scripts\uvicorn --factory app.main:app_factory --host 127.0.0.1 --port 8780
```

`fake_field.py` writes contract-valid messages through the real validator directly into the database, so the ingestion counters of a running panel stay at zero.

## Demo mode

`python -m dev.demo --scenario <name>` (from `monitor/`, after building the frontend) runs the panel against a recorded scenario without any VM, broker or SSH: it serves the scenario's Prometheus answers, keeps `current.json` fresh, creates the user `demo` with a random password written to `.demo/login.txt` (ignored by git), turns every broker off and starts uvicorn on `127.0.0.1:8780`. `--list` prints the scenarios in `dev/scenarios/`: `idle`, `fog-run`, `fog-run-faults`, `hub-unreachable`, `cloud-outage-run` (live windows with an outage) and `field-two-nodes` (hub up, two hours of N1 and N2 data seeded with `fake_field.py`, nodewatch answers). Each scenario carries its expected state, and `tests/test_demo.py` checks it.

`python -m dev.demo --scenario <name> --campaign` also seeds run `meta.json` files and the analysis fixture with `dev/fake_campaign.py`. `python dev/screenshots.py --out <dir> --name <scenario> --pages overview` logs in to a running demo and saves light and dark PNGs at 1600 px with headless Chrome. Screenshots for each PR are kept in `docs/ui/screenshots/<branch>/`.

## Tests

Linux: `python3.12 tools/run_tests.py monitor`

Windows: `py -3.12 tools\run_tests.py monitor`

Frontend, Node 22 or 24: `cd monitor/frontend && npm ci && npm run lint && npm run typecheck && npm run build`

Rule tests need `promtool`: `cd monitor/prometheus/tests && promtool test rules agri_test.yml`. `tests/test_observation.py` runs it when present and skips with the reason otherwise; with `REQUIRE_PROMTOOL=1`, as in CI, its absence is a failure.

The comparison loader is tested against `tests/fixtures/comparison_output`, a schema-valid fixture and not analysis output. The test with the real synthetic output of M6 is added with M6.
