import json
from dataclasses import replace

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from app.analytics import DEFAULT_RANGE, RANGES, SOURCE_RAW, SOURCE_SUMMARY, compute_window
from app.auth import hash_password
from app.main import create_app
from app.prom import PromClient, lt_rules

from .conftest import NOW, PASSWORD, ROOT, feed, power, sensor

DAY = 86400


class Prom:
    def __init__(self, first_main=NOW - 15 * DAY, first_lt=NOW - 20 * DAY):
        self.calls: list[tuple[str, str]] = []
        self.first = {"prom.test": first_main, "lt.test": first_lt}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        query = request.url.params.get("query", "")
        self.calls.append((host, query))
        if query.startswith("min_over_time(timestamp("):
            result = [{"metric": {}, "value": [NOW, str(self.first[host])]}]
            return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})
        if request.url.path == "/api/v1/query_range":
            start, end, step = (float(request.url.params[k]) for k in ("start", "end", "step"))
            values = [[t, "7"] for t in range(int(start), int(end) + 1, int(step))]
            result = [{"metric": {"vm": "fog", "instance": "fog:9100"}, "values": values}]
            return httpx.Response(200, json={"status": "success", "data": {"resultType": "matrix", "result": result}})
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": []}})


@pytest.fixture
def world(settings, clock, tmp_path):
    prom = Prom()
    state = tmp_path / "state"
    state.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    app = create_app(replace(settings, prometheus_lt_url="http://lt.test", state_dir=state, run_data_dir=data),
                     prom_transport=httpx.MockTransport(prom), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/login", json={"username": "alice", "password": PASSWORD}).status_code == 200
        yield client, app, prom, state, data


def test_old_ranges_and_default_stay_and_long_ranges_are_added():
    assert list(RANGES)[:10] == ["5m", "15m", "30m", "1h", "3h", "6h", "12h", "24h", "2d", "7d"]
    assert RANGES["30d"] == 30 * DAY and RANGES["90d"] == 90 * DAY and RANGES["365d"] == 365 * DAY
    assert DEFAULT_RANGE == "1h"


@pytest.mark.parametrize("key,source,max_step", [("7d", SOURCE_RAW, 3600), ("30d", SOURCE_RAW, 3 * 3600), ("90d", SOURCE_SUMMARY, 6 * 3600),
                                                 ("365d", SOURCE_SUMMARY, DAY)])
def test_window_picks_source_and_a_few_hundred_points(key, source, max_step):
    w = compute_window(RANGES[key], 400, 5, NOW)
    assert w.source == source and w.step <= max_step
    assert 150 <= (w.end - w.start) / w.step <= 800
    if source == SOURCE_SUMMARY:
        assert w.step >= 300


def client(lt=True):
    return PromClient("http://prom.test", 5, transport=httpx.MockTransport(Prom()), lt_url="http://lt.test" if lt else None)


def test_queries_follow_the_step_instead_of_sampling():
    prom = client()
    short = compute_window(RANGES["1h"], 800, 5, NOW)
    assert "avg_over_time" not in prom.series_query("ram", short) and "[" not in prom.series_query("ram", short)
    month = compute_window(RANGES["30d"], 400, 5, NOW)
    assert prom.series_query("ram", month).startswith(f"avg_over_time((100 * (1 - node_memory") and f"[{month.step}s:" in prom.series_query("ram", month)
    assert prom.series_query("cpu", month).count(f"[{month.rate_window}s]") == 2
    assert prom.series_query("cpu", month).count("[") == 2
    peak = prom.series_query("cpu", month, "max")
    assert peak.startswith("max_over_time((") and "irate(node_cpu_seconds_total" in peak and f"[{month.step}s:" in peak
    year = compute_window(RANGES["365d"], 400, 5, NOW)
    assert prom.series_query("cpu", year, "max") == f"max_over_time(agri_lt:vm_cpu:max5m[{year.step}s])"
    assert prom.series_query("disk", year) == f"avg_over_time(agri_lt:vm_disk:avg5m[{year.step}s])"


def test_summary_queries_go_to_the_long_term_prometheus(world):
    client_, _, prom, _, _ = world
    body = client_.get("/api/vm/series?metric=cpu&range=90d&points=400&agg=max").json()
    assert body["source"] == "summary" and body["agg"] == "max" and body["series"][0]["name"] == "fog"
    ranged = [(host, query) for host, query in prom.calls if "agri_lt:vm_cpu:max5m" in query and not query.startswith("min_over_time(timestamp")]
    assert ranged and all(host == "lt.test" for host, _ in ranged)
    raw = client_.get("/api/vm/series?metric=cpu&range=30d&points=400").json()
    assert raw["source"] == "raw" and raw["agg"] == "avg"
    assert client_.get("/api/vm/series?metric=cpu&range=90d&agg=p99").json() == {"error": "invalid_agg"}


def test_no_data_before_the_first_sample(world):
    client_, _, _, _, _ = world
    year = client_.get("/api/vm/series?metric=cpu&range=365d&points=400").json()
    assert year["first_ts"] == NOW - 20 * DAY and year["no_data_before"] == NOW - 20 * DAY
    hour = client_.get("/api/vm/series?metric=cpu&range=1h").json()
    assert hour["no_data_before"] is None


def test_summary_without_a_long_term_prometheus_is_a_clear_error():
    w = compute_window(RANGES["90d"], 400, 5, NOW)
    with pytest.raises(Exception, match="summary_unavailable"):
        client(lt=False).range_series("cpu", w)


def test_alert_history_follows_the_range(world):
    client_, _, prom, _, _ = world
    assert client_.get("/api/alerts/history").json()["window_s"] == DAY
    body = client_.get("/api/alerts/history?range=90d").json()
    assert body["window_s"] == 90 * DAY and body["source"] == "summary"
    assert any(host == "lt.test" and "agri_lt:alerts_firing:max5m" in query for host, query in prom.calls)


def test_database_series_give_bucket_max_and_first_record(world):
    client_, app, _, _, _ = world
    feed(app, "sensor", sensor(device="n1", ts=NOW - 100, soil=10.0, msg_id="a"))
    feed(app, "sensor", sensor(device="n1", ts=NOW - 95, soil=90.0, msg_id="b"))
    avg = client_.get("/api/field/sensors?metric=soil&range=1h&points=50&device=n1").json()
    peak = client_.get("/api/field/sensors?metric=soil&range=1h&points=50&device=n1&agg=max").json()
    value = lambda body: [v for _, v in body["series"][0]["points"] if v is not None][-1]  # noqa: E731
    assert value(avg) == 50.0 and value(peak) == 90.0
    assert avg["first_ts"] == NOW - 100 and avg["no_data_before"] == NOW - 100 and avg["source"] == "db"


def test_energy_is_not_integrated_over_long_ranges(world):
    client_, app, _, _, _ = world
    feed(app, "power", power(ts=NOW - 30, msg_id="p1"))
    feed(app, "power", power(ts=NOW - 20, msg_id="p2"))
    assert client_.get("/api/field/power?range=1h&device=n1").json()["energy_limited"] is False
    year = client_.get("/api/field/power?range=365d&device=n1").json()
    assert year["energy_limited"] is True and year["energy"] is None


def test_retention_default_is_400_days():
    from app.config import load_settings
    assert load_settings({"SESSION_SECRET": "x" * 40}).retention_days == 400
    assert "RETENTION_DAYS=400" in (ROOT / ".env.example").read_text(encoding="utf-8")


def test_long_term_rules_file_matches_the_code():
    groups = yaml.safe_load((ROOT / "prometheus" / "rules" / "lt.yml").read_text(encoding="utf-8"))["groups"]
    assert len(groups) == 1 and groups[0]["interval"] == "5m"
    assert {rule["record"]: rule["expr"] for rule in groups[0]["rules"]} == lt_rules()
    assert not any("alert" in rule for rule in groups[0]["rules"])


def test_prometheus_configs():
    main = yaml.safe_load((ROOT / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))
    node = next(job for job in main["scrape_configs"] if job["job_name"] == "node")
    assert node["scrape_interval"] == "5s" and main["global"]["scrape_interval"] == "10s"
    assert node["metric_relabel_configs"] == [{"source_labels": ["__name__"], "regex": "node_systemd_.*|node_scrape_collector_.*", "action": "drop"}]
    lt = yaml.safe_load((ROOT / "prometheus" / "prometheus-lt.yml").read_text(encoding="utf-8"))
    assert "rule_files" not in lt
    federate = lt["scrape_configs"][0]
    assert federate["metrics_path"] == "/federate" and federate["params"]["match[]"] == ['{__name__=~"agri_lt:.*"}'] and federate["honor_labels"] is True
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    main_cmd = " ".join(compose["prometheus"]["command"])
    lt_cmd = " ".join(compose["prometheus-lt"]["command"])
    assert "retention.time=${PROMETHEUS_RETENTION_TIME:-30d}" in main_cmd and "retention.size=${PROMETHEUS_RETENTION_SIZE:-12GB}" in main_cmd
    assert "retention.time=${PROMETHEUS_LT_RETENTION_TIME:-400d}" in lt_cmd and "retention.size=${PROMETHEUS_LT_RETENTION_SIZE:-1GB}" in lt_cmd
    assert compose["monitor"]["environment"]["PROMETHEUS_LT_URL"] == "http://prometheus-lt:9090"


def test_no_dropped_metric_is_used_anywhere():
    used = [path for path in (ROOT / "app").glob("*.py") if "node_systemd" in path.read_text(encoding="utf-8") or "node_scrape_collector" in path.read_text(encoding="utf-8")]
    rules = [path for path in (ROOT / "prometheus" / "rules").glob("*.yml") if "node_systemd" in path.read_text(encoding="utf-8")]
    assert used == [] and rules == []


def write_meta(data, matrix, run_id, status, finished, phases=None, error=None, **extra):
    folder = data / matrix / run_id
    folder.mkdir(parents=True)
    moments = phases or {"versions": finished - 900, "services": finished - 800, "warmup": finished - 700, "measure": finished - 600, "collect": finished - 10}
    meta = {"run_id": run_id, "status": status, "error": error, "gaps": [], "warnings": [], "condition": {"experiment": run_id.split("-")[0], "rep": 0, "arch": "fog"},
            "phases": {**moments, "finished": finished}, **extra}
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def test_campaign_filters_by_date_and_pages(world):
    client_, _, _, _, data = world
    for index in range(7):
        write_meta(data, "full", f"latency-fog-good-k{index:02d}", "ok", NOW - index * 20 * DAY)
    body = client_.get("/api/campaign?matrix=full&since=30d").json()
    assert body["filtered"] == 2 and [row["run_id"] for row in body["runs"]] == ["latency-fog-good-k00", "latency-fog-good-k01"]
    paged = client_.get("/api/campaign?matrix=full&page_size=3&page=3").json()
    assert paged["pages"] == 3 and paged["page"] == 3 and len(paged["runs"]) == 1 and paged["filtered"] == 7
    assert client_.get("/api/campaign?matrix=full&since=2w").json() == {"error": "invalid_since"}
    assert client_.get("/api/campaign?matrix=full&since=all").json()["filtered"] == 7


def test_failed_step_detail_and_recent_runs(world):
    client_, _, _, _, data = world
    write_meta(data, "field-f1", "f1-fog-tls0-k00", "ok", NOW - 3000, target="field")
    write_meta(data, "field-f1", "f1-fog-tls0-k01", "invalid", NOW - 100, target="field",
               phases={"versions": NOW - 900, "services": NOW - 800, "capture": NOW - 700}, error="wifi_txpower: iw refused",
               wifi_link={"wifi": "weak", "txpower": {"ok": False, "detail": "iw refused"}})
    rows = {row["run_id"]: row for row in client_.get("/api/campaign?matrix=field-f1").json()["runs"]}
    assert rows["f1-fog-tls0-k01"]["failed_step"] == "capture" and rows["f1-fog-tls0-k00"]["failed_step"] is None
    detail = client_.get("/api/campaign/run?matrix=field-f1&run_id=f1-fog-tls0-k01").json()
    steps = {step["name"]: step for step in detail["steps"]}
    assert detail["target"] == "field" and steps["capture"]["status"] == "fail" and "wifi_txpower" in steps["capture"]["detail"]
    assert steps["warmup"]["status"] == "skipped" and steps["services"]["duration_s"] == 100.0
    assert {c["name"]: c["status"] for c in detail["checks"]}["wifi_txpower"] == "fail"
    assert client_.get("/api/campaign/run?matrix=field-f1&run_id=..").status_code == 404
    recent = client_.get("/api/run/recent").json()["runs"]
    assert [r["run_id"] for r in recent] == ["f1-fog-tls0-k01", "f1-fog-tls0-k00"]


def write_state(state, **progress):
    current = {"phase": "measure", "run_id": "f1-fog-tls0-k00", "phase_started_at": NOW - 600, "phase_ends_at": None, "updated_at": NOW - 600,
               "done": 3, "total": 27, "condition": {"arch": "fog"}}
    (state / "current.json").write_text(json.dumps(current), encoding="utf-8")
    body = {"format": 1, "target": "field", "run_id": "f1-fog-tls0-k00", "planned": ["versions", "services", "warmup", "measure", "collect"],
            "meta": {"phases": {"versions": NOW - 900, "services": NOW - 800, "warmup": NOW - 720, "measure": NOW - 600}, "status": "running",
                     "panel_check": {"status": "clear"}, "config_check": None, "firmware_check": None},
            "operator": None, "last_error": None, "eta": {"phase_end": NOW + 300, "run_end": NOW + 400, "campaign_end": NOW + 9000, "remaining_runs": 23, "ratio": 1.1},
            "campaign": {"matrix": "field-f1", "done": 3, "total": 27}, "updated_at": NOW - 5}
    body.update(progress)
    (state / "progress.json").write_text(json.dumps(body), encoding="utf-8")


def test_run_progress_steps_checks_and_heartbeat(world):
    client_, _, _, state, _ = world
    write_state(state)
    body = client_.get("/api/run/current").json()
    assert body["stale"] is False
    progress = body["progress"]
    steps = {step["name"]: step["status"] for step in progress["steps"]}
    assert steps == {"versions": "done", "services": "done", "warmup": "done", "measure": "running", "collect": "pending"}
    assert {c["name"]: c["status"] for c in progress["checks"]}["panel"] == "pass"
    assert progress["eta"]["remaining_runs"] == 23 and progress["operator"] is None
    write_state(state, updated_at=NOW - 600)
    assert client_.get("/api/run/current").json()["stale"] is True


def test_operator_wait_and_last_error_are_passed_on(world):
    client_, _, _, state, _ = world
    write_state(state, operator={"text": "Cut the power of N2 and press Enter at the same moment.", "since": NOW - 42},
                last_error={"kind": "campaign", "message": "fault.sh could not restore the wan fault, exit 4", "at": NOW - 1})
    progress = client_.get("/api/run/current").json()["progress"]
    assert progress["operator"] == {"text": "Cut the power of N2 and press Enter at the same moment.", "since": NOW - 42}
    assert progress["last_error"]["message"].startswith("fault.sh could not restore")


def test_broken_progress_file_is_ignored(world):
    client_, _, _, state, _ = world
    write_state(state)
    (state / "progress.json").write_text("{broken", encoding="utf-8")
    body = client_.get("/api/run/current").json()
    assert body["progress"] == {"available": False} and body["phase"] == "measure"


def test_finished_runs_list_only_recorded_checks_and_read_ok_flags():
    from app.runprogress import checks
    meta = {"phases": {"versions": 1.0, "finished": 2.0}, "profile_check": {"ok": True}, "store_forward_check": {"ok": False, "problems": ["queue on"]}}
    assert checks("virtual", meta) == [{"name": "profile", "status": "pass", "reason": ""}, {"name": "store_forward", "status": "fail", "reason": "queue on"}]
    running = checks("virtual", {"phases": {"versions": 1.0}})
    assert len(running) == 9 and {c["status"] for c in running} == {"pending"}


def test_cpu_is_idle_over_all_modes_with_no_division_by_zero():
    from app.prom import PEAK_QUERIES, QUERIES
    for query, function in ((QUERIES["cpu"], "rate"), (PEAK_QUERIES["cpu"], "irate")):
        assert query.startswith(f'100 * (1 - sum by (vm, instance) ({function}(node_cpu_seconds_total{{job="node",mode="idle"}}[{{w}}s]))')
        assert query.endswith(f' / (sum by (vm, instance) ({function}(node_cpu_seconds_total{{job="node"}}[{{w}}s])) > 0))')
        assert "avg by" not in query
