import csv
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.comparison import REQUIRED_CHARTS, RQS, ComparisonError, list_outputs, load_comparison, source_csv_path
from app.main import create_app

from .conftest import NOW, PASSWORD, ROOT, feed, power, prom_handler, sensor, status

FIXTURE = Path(__file__).parent / "fixtures" / "comparison_output"
RULES = yaml.safe_load((ROOT / "prometheus" / "rules" / "agri.yml").read_text(encoding="utf-8"))
ALERTS = {rule["alert"]: rule for group in RULES["groups"] for rule in group["rules"]}
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def test_fixture_has_every_required_chart():
    assert list_outputs(FIXTURE) == ["."]
    for rq in RQS:
        result = load_comparison(FIXTURE, ".", rq)
        assert result["status"] == "ok" and result["missing"] == [], result["reason"]
        assert {c["id"] for c in result["charts"]} >= set(REQUIRED_CHARTS[rq])
        assert all(c["source_available"] and c["has_data"] for c in result["charts"])
        assert result["manifest"]["file"] == "manifest.json"


def test_fixture_is_deterministic_json():
    for rq in RQS:
        raw = (FIXTURE / rq / "panel_summary.json").read_text(encoding="utf-8")
        assert raw == json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def test_error_bands_markers_and_estimated_survive_the_loader():
    rq1 = {c["id"]: c for c in load_comparison(FIXTURE, ".", "rq1_performance")["charts"]}
    point = rq1["rq1_latency_rural"]["series"][0]["points"][0]
    assert point["low"] < point["y"] < point["high"]
    assert rq1["rq1_scaling_p95"]["markers"][0]["value"] == 500
    rq3 = {c["id"]: c for c in load_comparison(FIXTURE, ".", "rq3_cost_security")["charts"]}
    assert rq3["rq3_server_energy_estimated"]["estimated"] is True


@pytest.fixture
def analysis(tmp_path):
    root = tmp_path / "analysis"
    shutil.copytree(FIXTURE, root / "campaign-a")
    return root


def summary_path(root, rq="rq1_performance"):
    return root / "campaign-a" / rq / "panel_summary.json"


def test_outputs_are_listed_as_folders(analysis):
    (analysis / "not-output").mkdir()
    assert list_outputs(analysis) == ["campaign-a"]
    assert list_outputs(analysis / "absent") == []


def test_missing_summary_is_reported(analysis):
    summary_path(analysis).unlink()
    result = load_comparison(analysis, "campaign-a", "rq1_performance")
    assert result["status"] == "no_summary" and result["charts"] == []


def test_missing_manifest_is_reported(analysis):
    (analysis / "campaign-a" / "manifest.json").unlink()
    assert load_comparison(analysis, "campaign-a", "rq2_resilience")["manifest"] is None


@pytest.mark.parametrize("change", [
    lambda s: s.update(format=2),
    lambda s: s.update(rq="rq2_resilience"),
    lambda s: s["charts"][0].pop("source_csv"),
    lambda s: s["charts"][0].update(source_csv="../../secret.csv"),
    lambda s: s["charts"][0].update(kind="pie"),
    lambda s: s["charts"][0].pop("series"),
    lambda s: s["charts"].append(s["charts"][0]),
    lambda s: s["charts"][0].update(extra=1),
])
def test_invalid_summary_is_refused(analysis, change):
    path = summary_path(analysis)
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    result = load_comparison(analysis, "campaign-a", "rq1_performance")
    assert result["status"] == "invalid" and result["charts"] == []


def test_broken_json_and_nan_are_refused(analysis):
    path = summary_path(analysis)
    path.write_text('{"format": NaN}', encoding="utf-8")
    assert load_comparison(analysis, "campaign-a", "rq1_performance")["status"] == "invalid"


def test_missing_required_chart_is_named(analysis):
    path = summary_path(analysis)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["charts"] = [c for c in data["charts"] if c["id"] != "rq1_dunn_table"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_comparison(analysis, "campaign-a", "rq1_performance")["missing"] == ["rq1_dunn_table"]


def test_chart_without_values_is_marked(analysis):
    path = summary_path(analysis)
    data = json.loads(path.read_text(encoding="utf-8"))
    for series in data["charts"][0]["series"]:
        series["points"] = []
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_comparison(analysis, "campaign-a", "rq1_performance")["charts"][0]["has_data"] is False


@pytest.mark.parametrize("output,rq,name", [
    ("../x", "rq1_performance", "kruskal.csv"),
    ("campaign-a", "../..", "kruskal.csv"),
    ("campaign-a", "rq1_performance", "../manifest.json"),
    ("campaign-a", "rq1_performance", "panel_summary.json"),
    ("campaign-a", "rq1_performance", "absent.csv"),
])
def test_source_csv_paths_are_confined(analysis, output, rq, name):
    with pytest.raises(ComparisonError):
        source_csv_path(analysis, output, rq, name)


@pytest.fixture
def world(tmp_path, settings, clock):
    from dataclasses import replace
    state = tmp_path / "state"
    state.mkdir()
    data = tmp_path / "runs"
    analysis = tmp_path / "analysis"
    shutil.copytree(FIXTURE, analysis / "campaign-a")
    configured = replace(settings, state_dir=state, run_data_dir=data, analysis_dir=analysis)
    app = create_app(configured, prom_transport=httpx.MockTransport(prom_handler), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/login", json={"username": "alice", "password": PASSWORD}).status_code == 200
        yield client, app, state, data, analysis


def write_meta(data, run_id, status="ok", family="latency", rep=1, arch="fog", **extra):
    folder = data / "pilot" / run_id
    folder.mkdir(parents=True)
    meta = {"format": 1, "run_id": run_id, "status": status, "error": extra.pop("error", None),
            "condition": {"experiment": family, "rep": rep, "arch": arch, "profile": "rural", "devices": 10,
                          "outage_s": 0, "store_forward": True},
            "clock_offset": {"max_abs_offset_ms": 0.4}, "store_forward_check": {"ok": True},
            "phases": {"versions": 100.0, "measure": 150.0, "finished": 400.0}, **extra}
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


@pytest.mark.parametrize("block, shown", [
    ({"status": "pass", "detail": "x"}, True),
    ({"status": "fail", "detail": "x"}, False),
    ({"status": "skipped", "detail": "x"}, None),
])
def test_campaign_page_reads_orchestrator_profile_check(world, block, shown):
    client, _, _, data, _ = world
    write_meta(data, "latency-fog-rural-n10-i5-k01", profile_check=block)
    run = client.get("/api/campaign").json()["runs"][0]
    assert run["profile_check"] is shown


def test_campaign_page_reads_meta_files(world):
    client, _, _, data, _ = world
    write_meta(data, "latency-fog-rural-n10-i5-k01")
    write_meta(data, "latency-edge-rural-n10-i5-k01", status="invalid", arch="edge", error="panel broker connection open")
    write_meta(data, "outage-fog-rural-n10-i5-o30-sf1-k02", status="incomplete", family="outage", rep=2,
               gaps=[{"kind": "missing", "detail": "fog/decision/cpu_cores"}])
    (data / "pilot" / "_attempts" / "old.1").mkdir(parents=True)
    (data / "pilot" / "_attempts" / "old.1" / "meta.json").write_text('{"run_id": "old", "status": "failed"}', encoding="utf-8")
    plan = ["latency-fog-rural-n10-i5-k01", "latency-edge-rural-n10-i5-k01", "latency-cloud-rural-n10-i5-k01",
            "outage-fog-rural-n10-i5-o30-sf1-k02"]
    (data / "pilot" / "campaign.json").write_text(json.dumps({"plan": plan}), encoding="utf-8")
    body = client.get("/api/campaign").json()
    assert body["matrix"] == "pilot" and body["total_runs"] == 3
    runs = {r["run_id"]: r for r in body["runs"]}
    assert "old" not in runs
    ok = runs["latency-fog-rural-n10-i5-k01"]
    assert ok["status"] == "ok" and ok["clock_offset_ms"] == 0.4 and ok["duration_s"] == 300.0
    assert ok["store_forward_check"] is True and ok["profile_check"] is None
    assert runs["latency-edge-rural-n10-i5-k01"]["reason"] == "panel broker connection open"
    assert runs["outage-fog-rural-n10-i5-o30-sf1-k02"]["reason"] == "fog/decision/cpu_cores"
    assert body["progress"] == [
        {"family": "latency", "round": 1, "total": 3, "ended": 2, "ok": 1},
        {"family": "outage", "round": 2, "total": 1, "ended": 1, "ok": 0},
    ]


def test_campaign_filters_and_csv(world):
    client, _, _, data, _ = world
    write_meta(data, "latency-fog-rural-n10-i5-k01")
    write_meta(data, "latency-edge-rural-n10-i5-k01", status="invalid", arch="edge", error="=SUM(A1)")
    assert [r["run_id"] for r in client.get("/api/campaign?status=invalid").json()["runs"]] == ["latency-edge-rural-n10-i5-k01"]
    assert [r["arch"] for r in client.get("/api/campaign?arch=fog").json()["runs"]] == ["fog"]
    rows = list(csv.reader(io.StringIO(client.get("/api/campaign/runs.csv?status=ok").content.decode("utf-8-sig"))))
    assert rows[0][0] == "run_id" and len(rows) == 2
    assert rows[1][rows[0].index("status")] == "ok"
    rows = list(csv.reader(io.StringIO(client.get("/api/campaign/runs.csv?lang=tr&status=invalid").content.decode("utf-8-sig"))))
    assert rows[0][0] == "run_id"
    assert "'=SUM(A1)" in rows[1]
    assert client.get("/api/campaign?matrix=../x").json() == {"error": "unknown_matrix"}


def test_no_campaign_data(world):
    body = world[0].get("/api/campaign").json()
    assert body["matrix"] is None and body["runs"] == []


def test_eta_only_while_running(world):
    client, _, state, data, _ = world
    write_meta(data, "latency-fog-rural-n10-i5-k01")
    assert client.get("/api/campaign").json()["ends_at"] is None
    (state / "current.json").write_text(json.dumps({"phase": "measure", "eta_s": 100, "updated_at": NOW}), encoding="utf-8")
    assert client.get("/api/campaign").json()["ends_at"] == NOW + 100


def test_comparison_routes(world):
    client, _, _, _, _ = world
    assert client.get("/api/comparison/outputs").json()["outputs"] == ["campaign-a"]
    body = client.get("/api/comparison?output=campaign-a&rq=rq2_resilience").json()
    assert body["status"] == "ok" and body["manifest"]["fields"]
    response = client.get("/api/comparison/csv?output=campaign-a&rq=rq2_resilience&name=outage.csv")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert client.get("/api/comparison?output=../..&rq=rq1_performance").status_code == 404
    assert client.get("/api/comparison?output=campaign-a&rq=x").status_code == 404
    assert client.get("/api/comparison/csv?output=campaign-a&rq=rq1_performance&name=..%2Fmanifest.json").status_code == 404


def test_no_output_is_said_plainly(tmp_path, world):
    client, _, _, _, analysis = world
    shutil.rmtree(analysis)
    assert client.get("/api/comparison/outputs").json()["outputs"] == []


def test_run_routes(world):
    client, _, state, _, _ = world
    current = client.get("/api/run/current").json()
    assert current["phase"] == "idle" and current["broker_gate"]["connected"] is False
    (state / "current.json").write_text(json.dumps({"phase": "warmup", "run_id": "r", "updated_at": NOW - 100}), encoding="utf-8")
    current = client.get("/api/run/current").json()
    assert current["phase"] == "warmup" and current["stale"] is True
    (state / "live.json").write_text(json.dumps({"run_id": "r", "windows": [{"t": NOW, "n_results": 1}]}), encoding="utf-8")
    live = client.get("/api/run/live").json()
    assert live["indicative"] is True and live["windows"][0]["n_results"] == 1 and live["windows"][0]["p50_ms"] is None


def test_overview(world):
    client, app, state, _, _ = world
    feed(app, "status", status(node="router", wan_state="down"))
    feed(app, "status", status(node="hub"))
    body = client.get("/api/overview").json()
    assert body["wan_state"] == "down" and body["hub_status"]["wan_state"] == "up"
    assert {n["vm"] for n in body["nodes"]} == {"edge1", "cloud"}
    (state / "current.json").write_text(json.dumps({"phase": "measure", "wan_state": "up", "placement": "fog", "profile": "rural", "updated_at": NOW}), encoding="utf-8")
    body = client.get("/api/overview").json()
    assert (body["wan_state"], body["placement"], body["profile"]) == ("up", "fog", "rural")


def test_alerts_come_from_prometheus(auth_client):
    body = auth_client.get("/api/alerts").json()
    assert body["available"] is True
    assert [a["name"] for a in body["alerts"]] == ["NoResultsDuringMeasure", "TargetDown", "DiskAbove85"]
    assert body["alerts"][1]["subject"] == "fog"
    assert body["alerts"][2]["state"] == "pending"


def test_alerts_report_a_missing_prometheus(tmp_path, settings, clock):
    app = create_app(settings, prom_transport=httpx.MockTransport(lambda r: httpx.Response(503)), clock=clock)
    app.state.db.set_user("alice", hash_password(PASSWORD))
    with TestClient(app, base_url="https://testserver") as client:
        client.post("/login", json={"username": "alice", "password": PASSWORD})
        assert client.get("/api/alerts").json()["available"] is False
        assert client.get("/api/overview").json()["prom_error"] == "prometheus_unavailable"


def test_infrastructure_metrics(auth_client):
    vms = auth_client.get("/api/vms").json()["vms"]
    assert {"offset_ms", "disk", "steal"} <= set(vms[0])
    for metric in ("offset_ms", "disk", "steal"):
        assert auth_client.get(f"/api/vm/series?metric={metric}").status_code == 200
    assert auth_client.get("/api/containers").json()["containers"][0]["name"] == "decision"
    brokers = auth_client.get("/api/brokers").json()["brokers"]
    assert brokers[0]["vm"] == "cloud" and brokers[0]["clients"] == 3.0


def test_field_page_data(auth_client, app):
    feed(app, "sensor", sensor(device="n1", soil_moisture_30=33.0, soil_temp_c=18.0))
    feed(app, "status", status(node="n1", uptime_s=50.0, buffer_len=1, wifi_rssi=-60))
    feed(app, "status", status(node="fieldfog", ts=NOW - 8, wan_state="down"))
    feed(app, "power", power(tls=True, arch="cloud"))
    body = auth_client.get("/api/field/nodes").json()
    assert body["devices"]["n1"]["heartbeat"]["wifi_rssi"] == -60
    assert body["devices"]["n1"]["reading"]["soil_moisture_30"] == 33.0
    assert body["devices"]["n2"]["heartbeat"] is None
    assert (body["hub"]["mode"], body["hub"]["tls"], body["hub"]["wan_state"]) == ("cloud", True, "down")
    assert body["hub"]["faults"][0]["wan_state"] == "down"
    feed(app, "status", status(node="nodewatch", ts=NOW - 2, event="node_lost", target="n2"))
    events = auth_client.get("/api/field/node-events?range=5m").json()["events"]
    assert events == [{"node": "nodewatch", "ts": NOW - 2, "event": "node_lost", "target": "n2"}]


def test_field_page_shows_absent_values_as_null_and_never_zero(auth_client, app):
    n1 = {"device_id": "n1", "arch": "fog", "ts": NOW - 9, "soil_moisture": 38.0, "soil_temp_c": 18.0, "source": "esp32", "msg_id": "n1.1.1.1"}
    n2 = {"device_id": "n2", "arch": "fog", "ts": NOW - 9, "temp_c": 19.0, "humidity": 60.0, "source": "esp32", "msg_id": "n2.1.1.1"}
    feed(app, "sensor", n1)
    feed(app, "sensor", n2)
    devices = auth_client.get("/api/field/nodes").json()["devices"]
    assert devices["n1"]["reading"]["humidity"] is None and devices["n1"]["reading"]["temp_c"] is None
    assert devices["n2"]["reading"]["soil_moisture"] is None
    assert devices["n2"]["reading"]["humidity"] == 60.0
    empty = auth_client.get("/api/field/sensors?metric=humidity&range=5m&device=n1").json()
    assert empty["series"] == []
    soil = auth_client.get("/api/field/sensors?metric=soil&range=5m&device=n2").json()
    assert soil["series"] == []
    assert auth_client.get("/api/field/sensors?metric=humidity&range=5m&device=n2").json()["series"][0]["name"] == "n2"


def test_sensor_export_leaves_absent_values_empty(auth_client, app):
    feed(app, "sensor", {"device_id": "n1", "arch": "fog", "ts": NOW - 9, "soil_moisture": 38.0, "source": "esp32", "msg_id": "n1.1.1.1"})
    lines = auth_client.get("/api/export/sensors.csv?range=5m&lang=en").text.lstrip("\ufeff").splitlines()
    cells = next(csv.DictReader(lines))
    assert cells["soil_moisture_pct"] == "38.0"
    assert cells["temp_c"] == "" and cells["humidity_pct"] == ""


def test_internal_route_is_absent_from_the_public_app(app, auth_client, client):
    assert not [r.path for r in app.routes if "internal" in getattr(r, "path", "")]
    assert auth_client.get("/api/internal/broker-state").status_code == 404


def test_internal_route_needs_login_on_the_public_port_too(client):
    assert client.get("/api/internal/broker-state").status_code == 401


def test_nginx_never_reaches_the_internal_listener():
    conf = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert re.search(r"location /api/internal/? \{\s*return 404;\s*\}", conf)
    assert "8081" not in conf
    assert re.findall(r"server (\S+);", conf) == ["172.28.0.20:8080"]
    assert set(re.findall(r"proxy_pass (\S+);", conf)) == {"http://monitor"}


def test_internal_port_is_published_on_loopback_only():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert compose["services"]["monitor"]["ports"] == ["127.0.0.1:8081:8081"]


def test_panel_has_no_write_routes(app):
    allowed = {("POST", "/login"), ("POST", "/logout")}
    writes = {(method, route.path) for route in app.routes for method in getattr(route, "methods", set()) & MUTATING}
    assert writes == allowed


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
@pytest.mark.parametrize("path", ["/api/run/current", "/api/placement", "/api/network/profile", "/api/experiments/start",
                                  "/api/experiments/stop", "/api/campaign"])
def test_write_requests_are_refused(auth_client, method, path):
    assert getattr(auth_client, method)(path).status_code in (404, 405)


def test_old_statistics_are_gone(auth_client):
    assert auth_client.get("/api/latency").status_code == 404
    assert auth_client.get("/api/field/resilience").status_code == 404
    from app import analytics, field
    assert not hasattr(analytics, "summarize") and not hasattr(analytics, "percentile")
    assert not hasattr(field, "latency_table")


def test_rules_parse_and_name_every_required_alert():
    assert set(ALERTS) == {"TargetDown", "PlacementServiceDown", "DiskAbove85", "ClockOffsetHigh", "ClockOffsetHighDuringMeasure",
                           "BrokerDown", "QueueGrowingWithWanUp", "NoResultsDuringMeasure", "CpuStealHigh", "FieldHeartbeatLost"}
    for rule in ALERTS.values():
        assert rule["labels"]["severity"] in ("info", "warning", "critical")
        assert rule["expr"].count("(") == rule["expr"].count(")")


def test_rule_thresholds_match_the_addendum():
    assert ALERTS["TargetDown"]["for"] == "30s" and ALERTS["PlacementServiceDown"]["for"] == "30s"
    assert "> 85" in ALERTS["DiskAbove85"]["expr"]
    assert "> 0.001" in ALERTS["ClockOffsetHigh"]["expr"]
    assert ALERTS["QueueGrowingWithWanUp"]["for"] == "2m" and "sf_link_up == 1" in ALERTS["QueueGrowingWithWanUp"]["expr"]
    assert "[1m]" in ALERTS["NoResultsDuringMeasure"]["expr"] and 'phase="measure"' in ALERTS["NoResultsDuringMeasure"]["expr"]
    assert 'mode="steal"' in ALERTS["CpuStealHigh"]["expr"] and "> 5" in ALERTS["CpuStealHigh"]["expr"]
    assert "nodewatch_node_up == 0" in ALERTS["FieldHeartbeatLost"]["expr"]


def test_clock_offset_is_critical_only_during_measure():
    assert ALERTS["ClockOffsetHigh"]["labels"]["severity"] == "warning"
    assert "unless on ()" in ALERTS["ClockOffsetHigh"]["expr"]
    assert ALERTS["ClockOffsetHighDuringMeasure"]["labels"]["severity"] == "critical"
    assert 'and on () (agri_run_phase{phase="measure"} == 1)' in ALERTS["ClockOffsetHighDuringMeasure"]["expr"]


def test_every_alert_has_a_label_in_both_languages():
    labels = (ROOT / "frontend" / "src" / "lib" / "labels.ts").read_text(encoding="utf-8")
    for lang in ("en", "tr"):
        data = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
        assert set(data["alert"]) == set(ALERTS)
    for name in ALERTS:
        assert f'{name}: "alert.{name}"' in labels


def test_prometheus_loads_and_mounts_rules():
    config = yaml.safe_load((ROOT / "prometheus" / "prometheus.yml").read_text(encoding="utf-8"))
    assert config["rule_files"] == ["/etc/prometheus/rules/*.yml"]
    assert "alerting" not in config
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "./prometheus/rules:/etc/prometheus/rules:ro" in compose["services"]["prometheus"]["volumes"]
    assert "alertmanager" not in compose["services"]


def test_rule_tests_cover_every_alert():
    tests = yaml.safe_load((ROOT / "prometheus" / "tests" / "agri_test.yml").read_text(encoding="utf-8"))
    names = {case["alertname"] for test in tests["tests"] for case in test["alert_rule_test"]}
    assert names == set(ALERTS)


def test_rule_tests_run_with_promtool():
    promtool = shutil.which("promtool")
    if promtool is None:
        if os.environ.get("REQUIRE_PROMTOOL"):
            pytest.fail("REQUIRE_PROMTOOL is set but promtool was not found")
        pytest.skip("promtool not installed: the rule tests in prometheus/tests/agri_test.yml were not run here")
    folder = ROOT / "prometheus" / "tests"
    for name in ("agri_test.yml", "lt_test.yml"):
        result = subprocess.run([promtool, "test", "rules", name], cwd=folder, capture_output=True, text=True)
        assert result.returncode == 0, name + result.stdout + result.stderr
    checks = [["check", "rules", "rules/agri.yml", "rules/lt.yml"], ["check", "config", "prometheus-lt.yml"], ["check", "config", "--syntax-only", "prometheus.yml"]]
    for args in checks:
        result = subprocess.run([promtool, *args], cwd=ROOT / "prometheus", capture_output=True, text=True)
        assert result.returncode == 0, " ".join(args) + result.stdout + result.stderr
