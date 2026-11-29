import csv
import io

import httpx
import pytest

from app.exports import CSV_HEADERS, EXPORTS
from app.field import SENSOR_METRICS
from app.prom import PromClient

from .conftest import NOW, ROOT, actuator, anomaly, command, feed, power, result, sensor, status

PROTECTED = [
    "/api/me", "/api/config", "/api/vms", "/api/vm/series", "/api/targets", "/api/containers", "/api/brokers", "/api/alerts",
    "/api/overview", "/api/status", "/api/resources", "/api/network", "/api/alerts/history", "/api/run/current", "/api/run/live", "/api/run/recent", "/api/campaign", "/api/campaign/runs.csv", "/api/campaign/run",
    "/api/comparison/outputs", "/api/comparison", "/api/comparison/csv", "/api/field/nodes", "/api/field/node-events",
    "/api/field/sensors", "/api/field/events", "/api/field/power", "/api/ingest/status",
    "/api/export/results.csv", "/api/export/sensors.csv", "/api/export/events.csv", "/api/export/power.csv",
    "/api/export/commands.csv", "/api/export/anomalies.csv", "/api/export/status.csv",
]


@pytest.mark.parametrize("path", PROTECTED)
def test_every_api_endpoint_requires_login(client, path):
    r = client.get(path)
    assert r.status_code == 401
    assert r.json() == {"error": "unauthorized"}


def test_every_route_is_covered(app):
    open_routes = {"/", "/login", "/logout", "/favicon.svg", "/assets/{name}", "/healthz", "/api/export/{name}.csv"}
    routes = {r.path for r in app.routes if hasattr(r, "path")}
    assert routes - open_routes == set(PROTECTED) - {f"/api/export/{n}.csv" for n in EXPORTS}


def test_no_endpoint_bypasses_login_for_data(client):
    assert client.post("/api/ingest", json=[]).status_code == 401


def test_pages_redirect_to_login(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"
    assert client.get("/login").status_code == 200


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_docs_disabled(auth_client, path):
    assert auth_client.get(path).status_code == 404


def test_static_assets_public_but_safe(client):
    assert client.get("/assets/app.js").status_code == 200
    assert client.get("/assets/..%2f..%2fetc").status_code == 404
    assert client.get("/assets/.hidden").status_code == 404


def test_security_headers(client):
    h = client.get("/login").headers
    assert "default-src 'self'" in h["content-security-policy"]
    assert h["x-frame-options"] == "DENY"
    assert h["x-content-type-options"] == "nosniff"
    assert h["cache-control"] == "no-store"


def test_error_codes_are_language_neutral(auth_client):
    assert auth_client.get("/api/vm/series?metric=x").json() == {"error": "invalid_metric"}
    assert auth_client.get("/api/vm/series?range=99y").json() == {"error": "invalid_range"}
    assert auth_client.get("/api/field/sensors?arch=mist").json() == {"error": "invalid_arch"}
    assert auth_client.get("/api/field/sensors?device=%3Cscript%3E").json() == {"error": "invalid_device"}
    assert auth_client.get("/api/field/power?metric=x").json() == {"error": "invalid_metric"}
    assert auth_client.get("/api/vm/series?points=0").json() == {"error": "invalid_request"}
    assert auth_client.get("/api/export/messages.csv").status_code == 404
    assert auth_client.get("/api/export/users.csv").status_code == 404


def test_vm_status_and_series(auth_client):
    body = auth_client.get("/api/vms").json()
    assert [v["vm"] for v in body["vms"]] == ["cloud", "edge1"]
    assert body["vms"][0]["up"] is True and body["vms"][0]["cpu"] == 42.5
    series = auth_client.get("/api/vm/series?metric=cpu&range=1h&points=800").json()
    assert series["step"] >= 5
    points = series["series"][0]["points"]
    assert any(v is None for _, v in points)


def test_target_health_per_job(auth_client):
    assert auth_client.get("/api/targets").json()["jobs"] == [
        {"job": "decision", "up": 1, "total": 2}, {"job": "node", "up": 1, "total": 2},
    ]


def test_prometheus_down_gives_code(auth_client, app):
    prom_client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)), base_url="http://x")
    for route in app.routes:
        if getattr(route, "path", "") == "/api/vms":
            closure = {c.cell_contents.__class__.__name__: c.cell_contents for c in route.endpoint.__closure__}
            closure["PromClient"]._client = prom_client
    r = auth_client.get("/api/vms")
    assert r.status_code == 502 and r.json() == {"error": "prometheus_unavailable"}


def test_config_gives_the_rule(auth_client):
    body = auth_client.get("/api/config").json()
    assert (body["open_below"], body["close_above"]) == (30.0, 45.0)
    assert body["brokers"] == {"fog": False, "cloud": False, "hub": False}


def test_rule_matches_the_decision_service():
    text = (ROOT.parent / "services" / "decision" / "decision" / "config.py").read_text(encoding="utf-8")
    assert "open_below: float = 30.0" in text and "close_above: float = 45.0" in text


@pytest.mark.parametrize("metric", sorted(SENSOR_METRICS))
def test_sensor_metrics(auth_client, app, metric):
    feed(app, "sensor", sensor(device="n1", ts=NOW - 30, soil_moisture_30=33.0, soil_temp_c=18.0, pressure_hpa=1000.0,
                               lux=5.0, rain=2.0))
    feed(app, "sensor", sensor(device="plain", ts=NOW - 30))
    body = auth_client.get(f"/api/field/sensors?metric={metric}&range=5m").json()
    names = {s["name"] for s in body["series"]}
    assert "n1" in names
    if metric in ("soil", "temp", "humidity"):
        assert "plain" in names
    else:
        assert "plain" not in names
    assert (body["rule"] is not None) == (metric == "soil")


def test_sensor_series_overlays(auth_client, app):
    feed(app, "sensor", sensor(ts=NOW - 60, soil=25.0))
    feed(app, "anomaly", anomaly(ts=NOW - 60))
    feed(app, "anomaly", anomaly(ts=NOW - 50, msg_id="a-2", is_anomaly=False))
    feed(app, "actuator", actuator(ts=NOW - 40))
    feed(app, "status", status(node="router", ts=NOW - 100, wan_state="down"))
    body = auth_client.get("/api/field/sensors?metric=soil&range=5m").json()
    assert body["rule"] == {"open_below": 30.0, "close_above": 45.0}
    assert body["series"][0]["arch"] == "edge"
    assert len(body["anomalies"]) == 1 and body["anomalies"][0]["value"] == 25.0
    assert body["valves"] == [{"device_id": "dev-1", "arch": "edge", "start": NOW - 40, "end": None}]
    assert body["wan"] == [{"node": "router", "start": NOW - 100, "end": None}]


def test_events_and_command_confirmation(auth_client, app):
    feed(app, "cmd", command(msg_id="m-1"), key="dev-1")
    feed(app, "cmd", command(msg_id="m-2", action="close"), key="dev-1")
    feed(app, "actuator", actuator(msg_id="m-1"))
    body = auth_client.get("/api/field/events?range=5m").json()
    assert (body["commands"], body["confirmed"]) == (2, 1)
    assert body["events"][0]["action"] == "open"
    filtered = auth_client.get("/api/field/events?range=5m&device=other").json()
    assert (filtered["commands"], filtered["events"]) == (0, [])


def test_power_series_groups_energy_by_arch_and_tls(auth_client, app):
    for i in range(10):
        feed(app, "power", power(ts=NOW - 290 + i * 5, tls=False, arch="fog"))
    for i in range(10):
        feed(app, "power", power(ts=NOW - 100 + i * 5, tls=True, arch="fog", power_mw=200.0))
    body = auth_client.get("/api/field/power?metric=power&range=5m").json()
    groups = {(e["arch"], e["tls"]): e for e in body["energy"]}
    assert set(groups) == {("fog", False), ("fog", True)}
    assert groups[("fog", True)]["avg_mw"] == pytest.approx(200.0)
    assert groups[("fog", False)]["avg_mw"] == pytest.approx(100.0)
    assert [segment["tls"] for segment in body["tls"]] == [False, True]
    assert body["series"][0]["name"] == "n1"
    assert auth_client.get("/api/field/power?arch=cloud").json()["energy"] == []
    assert auth_client.get("/api/field/power?metric=voltage&range=5m").json()["series"][0]["points"][0][1] == 5.0


def read_csv(response):
    text = response.content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def seed_all(app):
    feed(app, "sensor", sensor(device="n1", soil_moisture_30=33.0))
    feed(app, "actuator", actuator(device="n1"))
    feed(app, "cmd", command(), key="n1")
    feed(app, "anomaly", anomaly(device="n1"))
    feed(app, "power", power(tls=True))
    feed(app, "status", status(node="nodewatch", event="node_lost", target="n2"))
    feed(app, "results", result())


@pytest.mark.parametrize("name,path,first", [
    ("results", "/api/export/results.csv?range=5m", "m-1"),
    ("sensors", "/api/export/sensors.csv?range=5m", "r.n1." + str(NOW - 10)),
    ("events", "/api/export/events.csv?range=5m", "m-1"),
    ("commands", "/api/export/commands.csv?range=5m", "m-1"),
    ("anomalies", "/api/export/anomalies.csv?range=5m", "a-1"),
    ("power", "/api/export/power.csv?range=5m", "p.n1." + str(NOW - 10)),
    ("status", "/api/export/status.csv?range=5m", "nodewatch"),
])
def test_csv_export_of_every_table(auth_client, app, name, path, first):
    seed_all(app)
    response = auth_client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = read_csv(response)
    assert rows[0][:len(EXPORTS[name]["columns"])] == [CSV_HEADERS[c] for c in EXPORTS[name]["columns"]]
    assert rows[1][0] == first
    assert rows[1][-1].endswith("Z")


def test_csv_headers_are_english_whatever_the_language(auth_client, app):
    seed_all(app)
    english = read_csv(auth_client.get("/api/export/events.csv?range=5m"))
    for lang in ("tr", "en", "xx"):
        response = auth_client.get(f"/api/export/events.csv?range=5m&lang={lang}")
        assert response.status_code == 200
        assert read_csv(response) == english
    assert english[0][0] == "msg_id" and "ts_utc" in english[0]
    assert "open" in english[1] and "threshold" in english[1]


def test_csv_filters(auth_client, app):
    seed_all(app)
    feed(app, "cmd", command(msg_id="other"), key="n9")
    feed(app, "sensor", sensor(device="n9", arch="cloud"))
    assert len(read_csv(auth_client.get("/api/export/sensors.csv?range=5m&arch=cloud"))) == 2
    assert len(read_csv(auth_client.get("/api/export/commands.csv?range=5m&arch=cloud"))) == 2
    assert len(read_csv(auth_client.get("/api/export/commands.csv?range=5m&device=n1"))) == 2


def test_every_export_column_has_an_english_header():
    for spec in EXPORTS.values():
        for column in spec["columns"]:
            assert column in CSV_HEADERS, column
            if column == "ts" or column.startswith("t_"):
                assert column + "_iso" in CSV_HEADERS, column
    assert all(value.isascii() for value in CSV_HEADERS.values())


def test_csv_headers_left_the_locale_files():
    import json
    for lang in ("en", "tr"):
        assert "csv" not in json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))


def test_csv_neutralises_formulas(auth_client, app):
    feed(app, "actuator", actuator(reason="=HYPERLINK(1)"))
    rows = read_csv(auth_client.get("/api/export/events.csv?range=5m"))
    assert "'=HYPERLINK(1)" in rows[1]


def test_retention_cleanup(client, app, clock):
    seed_all(app)
    feed(app, "sensor", sensor(ts=NOW - 40 * 86400, msg_id="kept"))
    feed(app, "sensor", sensor(ts=NOW - 410 * 86400, msg_id="old"))
    feed(app, "status", status(ts=NOW - 410 * 86400))
    removed = app.state.run_retention()
    assert removed["sensor_readings"] == 1 and removed["node_status"] == 1
    assert set(removed) >= {"messages", "commands", "anomalies", "power_readings", "actuator_events"}
    assert app.state.db.query("SELECT COUNT(*) AS c FROM sensor_readings")[0]["c"] == 2


def test_ingest_status(auth_client, app):
    seed_all(app)
    feed(app, "sensor", sensor(device="n1", soil_moisture_30=33.0))
    feed(app, "sensor", {"bad": 1}, key="n1", broker="cloud")
    body = auth_client.get("/api/ingest/status").json()
    assert body["accepted"]["fog"] == 7 and body["duplicates"]["fog"] == 1
    assert body["rejected"] == {"missing_field": 1}
    assert body["tables"]["commands"] == 1
    entries = {(t["topic"], t["broker"]): t for t in body["topics"]}
    assert entries[("agri/sensors/+", "fog")]["ok"] == 2
    assert entries[("agri/sensors/+", "cloud")]["error"] == 1


def test_vm_status_keeps_known_vms_without_samples():
    def handler(request):
        q = request.url.params.get("query", "")
        if q.startswith("up{job=~"):
            res = [{"metric": {"vm": vm, "job": "node"}, "value": [NOW, "1"]} for vm in ("access", "cloud")]
        elif q.startswith("up{"):
            res = [{"metric": {"vm": "cloud"}, "value": [NOW, "1"]}, {"metric": {"vm": "edge2"}, "value": [NOW, "0"]}]
        else:
            res = [{"metric": {"vm": "cloud"}, "value": [NOW, "42.5"]}]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": res}})

    rows = {row["vm"]: row for row in PromClient("http://x", 10, transport=httpx.MockTransport(handler)).vm_status(NOW)}
    assert list(rows) == ["access", "cloud", "edge2"]
    assert rows["cloud"]["up"] is True and rows["cloud"]["cpu"] == 42.5
    assert rows["edge2"]["up"] is False and rows["edge2"]["cpu"] is None
    assert rows["access"]["up"] is None and rows["access"]["ram"] is None
