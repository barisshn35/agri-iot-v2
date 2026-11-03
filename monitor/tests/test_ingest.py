import json
import sqlite3

import pytest
from agri_common import schema
from agri_common.schema import TOPIC_SEGMENT

from app.db import COLUMNS, TABLES, Database
from app.ingest import topic_class
from app.mqtt_client import TOPICS

from .conftest import NOW, actuator, anomaly, command, feed, power, result, sensor, status

VALID = {
    "sensor": (sensor(), "dev-1"),
    "actuator": (actuator(), "dev-1"),
    "anomaly": (anomaly(), "dev-1"),
    "power": (power(), "n1"),
    "status": (status(), "gateway-fog"),
    "results": (result(), "fog"),
    "cmd": (command(), "dev-1"),
}


def handle(app, topic, payload, broker="fog"):
    if not isinstance(payload, (bytes, str)):
        payload = json.dumps(payload)
    return app.state.ingestor.handle_message(topic, payload.encode() if isinstance(payload, str) else payload, broker)


def rows(app, table):
    return app.state.db.query(f"SELECT * FROM {table}")


def test_every_contract_topic_is_subscribed_and_stored():
    assert set(TOPICS) == {f"agri/{segment}/+" for segment in TOPIC_SEGMENT.values()}
    assert set(VALID) == set(TOPIC_SEGMENT) == set(TABLES) == set(COLUMNS)


@pytest.mark.parametrize("kind", sorted(VALID))
def test_each_kind_is_stored(app, kind):
    message, key = VALID[kind]
    assert feed(app, kind, message, key) == "ok"
    assert len(rows(app, TABLES[kind])) == 1
    assert feed(app, kind, message, key) == "duplicate"
    assert len(rows(app, TABLES[kind])) == 1


@pytest.mark.parametrize("kind", sorted(VALID))
def test_missing_required_field_rejected(app, kind):
    message, key = VALID[kind]
    required = schema.load_schema(kind)["required"]
    for field in required:
        broken = {k: v for k, v in message.items() if k != field}
        assert handle(app, schema.topic_for(kind, key), broken) == "missing_field", field
    assert rows(app, TABLES[kind]) == []


@pytest.mark.parametrize("kind", sorted(VALID))
def test_unknown_field_rejected_as_in_the_contract(app, kind):
    message, key = VALID[kind]
    assert handle(app, schema.topic_for(kind, key), {**message, "extra": 1}) == "unknown_field"


@pytest.mark.parametrize("kind,patch", [
    ("sensor", {"soil_moisture": 100.5}),
    ("sensor", {"arch": "mist"}),
    ("sensor", {"source": "lora"}),
    ("sensor", {"device_id": "<script>"}),
    ("sensor", {"temp_c": "21.5"}),
    ("sensor", {"lux": -1}),
    ("actuator", {"action": "toggle"}),
    ("actuator", {"decision_ms": -3}),
    ("actuator", {"reason": ""}),
    ("anomaly", {"is_anomaly": 1}),
    ("power", {"tls": "on"}),
    ("power", {"voltage_v": 99}),
    ("status", {"wan_state": "flaky"}),
    ("status", {"queue_len": -1}),
    ("status", {"queue_len": 1.5}),
    ("status", {"event": "node_gone"}),
    ("results", {"devices": 0}),
    ("results", {"msg_id": "bad id"}),
    ("cmd", {"action": "toggle"}),
])
def test_bad_values_rejected(app, kind, patch):
    message, key = VALID[kind]
    assert handle(app, schema.topic_for(kind, key), {**message, **patch}) == "bad_field"


def test_v1_power_mode_field_is_gone(app):
    legacy = {k: v for k, v in power().items() if k not in ("arch", "tls", "msg_id")}
    assert handle(app, "agri/power/n1", {**legacy, "mode": "local"}) in ("missing_field", "unknown_field")


def test_any_reason_text_is_accepted(app):
    assert feed(app, "actuator", actuator(reason="pump timeout")) == "ok"


def test_optional_sensor_fields_are_stored(app):
    message = sensor(device="n2", soil_moisture_30=33.0, soil_temp_c=18.5, pressure_hpa=1012.5, lux=500.0, rain=3.0)
    assert feed(app, "sensor", message) == "ok"
    row = rows(app, "sensor_readings")[0]
    assert (row["soil_moisture_30"], row["soil_temp_c"], row["pressure_hpa"], row["lux"], row["rain"]) == \
        (33.0, 18.5, 1012.5, 500.0, 3.0)


def test_absent_sensor_fields_are_stored_as_null(app):
    n1 = {"device_id": "n1", "arch": "fog", "ts": NOW - 9, "soil_moisture": 38.0, "soil_temp_c": 18.0, "source": "esp32", "msg_id": "n1.1.1.1"}
    n2 = {"device_id": "n2", "arch": "fog", "ts": NOW - 9, "temp_c": 19.0, "humidity": 60.0, "source": "esp32", "msg_id": "n2.1.1.1"}
    assert feed(app, "sensor", n1) == "ok"
    assert feed(app, "sensor", n2) == "ok"
    stored = {row["device_id"]: row for row in rows(app, "sensor_readings")}
    assert (stored["n1"]["soil_moisture"], stored["n1"]["temp_c"], stored["n1"]["humidity"]) == (38.0, None, None)
    assert (stored["n2"]["soil_moisture"], stored["n2"]["temp_c"], stored["n2"]["humidity"]) == (None, 19.0, 60.0)


def test_sensor_faults_are_stored_and_absent_ones_stay_null(app):
    failed = {"device_id": "n1", "arch": "fog", "ts": NOW - 9, "soil_moisture": 38.0, "sensor_faults": ["soil_moisture_30", "soil_temp_c"], "source": "esp32", "msg_id": "n1.1.1.1"}
    healthy = {"device_id": "n2", "arch": "fog", "ts": NOW - 9, "temp_c": 19.0, "source": "esp32", "msg_id": "n2.1.1.1"}
    assert feed(app, "sensor", failed) == "ok"
    assert feed(app, "sensor", healthy) == "ok"
    stored = {row["device_id"]: row for row in rows(app, "sensor_readings")}
    assert stored["n1"]["sensor_faults"] == "soil_moisture_30;soil_temp_c"
    assert stored["n1"]["soil_temp_c"] is None
    assert stored["n2"]["sensor_faults"] is None


def test_reading_with_an_unknown_or_valued_fault_is_rejected_and_not_stored(app):
    base = {"device_id": "n1", "arch": "fog", "ts": NOW - 9, "soil_moisture": 38.0, "source": "esp32", "msg_id": "n1.1.1.1"}
    assert feed(app, "sensor", {**base, "sensor_faults": ["battery"]}) != "ok"
    assert feed(app, "sensor", {**base, "sensor_faults": ["soil_moisture"]}) != "ok"
    assert rows(app, "sensor_readings") == []


def test_reading_without_a_measurement_is_rejected_and_not_stored(app):
    message = {"device_id": "n1", "arch": "fog", "ts": NOW - 9, "source": "esp32", "msg_id": "n1.1.1.1"}
    assert handle(app, "agri/sensors/n1", message) == "missing_field"
    assert rows(app, "sensor_readings") == []


def test_database_with_required_columns_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE sensor_readings (msg_id TEXT NOT NULL, device_id TEXT NOT NULL, arch TEXT NOT NULL, ts REAL NOT NULL,"
        " soil_moisture REAL NOT NULL, temp_c REAL NOT NULL, humidity REAL NOT NULL, source TEXT NOT NULL, soil_moisture_30 REAL,"
        " soil_temp_c REAL, pressure_hpa REAL, lux REAL, rain REAL, broker TEXT NOT NULL, UNIQUE (device_id, msg_id));"
        "CREATE INDEX ix_sensor_ts ON sensor_readings(ts);"
        "INSERT INTO sensor_readings VALUES ('m', 'vs-1', 'fog', 5.0, 40.0, 20.0, 60.0, 'virtual', NULL, NULL, NULL, NULL, NULL, 'fog');"
    )
    old.close()
    db = Database(path)
    db = Database(path)
    assert [dict(row)["soil_moisture"] for row in db.query("SELECT * FROM sensor_readings")] == [40.0]
    row = {"msg_id": "n", "device_id": "n1", "arch": "fog", "ts": 6.0, "soil_moisture": None, "temp_c": None, "humidity": None, "source": "esp32",
           "soil_moisture_30": None, "soil_temp_c": 18.0, "pressure_hpa": None, "lux": None, "rain": None}
    assert db.insert("sensor", row, "fog") is True
    indexes = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"ix_sensor_device_ts", "ix_sensor_ts"} <= indexes
    assert not db.query("SELECT name FROM sqlite_master WHERE name = 'sensor_readings_required'")
    assert [dict(row)["sensor_faults"] for row in db.query("SELECT * FROM sensor_readings ORDER BY ts")] == [None, None]
    faulted = {**row, "msg_id": "o", "ts": 7.0, "sensor_faults": ["lux"]}
    assert db.insert("sensor", faulted, "fog") is True
    assert db.query("SELECT sensor_faults FROM sensor_readings WHERE msg_id = 'o'")[0]["sensor_faults"] == "lux"


def test_database_without_the_fault_column_gets_it(tmp_path):
    path = tmp_path / "before.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE sensor_readings (msg_id TEXT NOT NULL, device_id TEXT NOT NULL, arch TEXT NOT NULL, ts REAL NOT NULL,"
        " soil_moisture REAL, temp_c REAL, humidity REAL, source TEXT NOT NULL, soil_moisture_30 REAL,"
        " soil_temp_c REAL, pressure_hpa REAL, lux REAL, rain REAL, broker TEXT NOT NULL, UNIQUE (device_id, msg_id));"
        "INSERT INTO sensor_readings VALUES ('m', 'n1', 'fog', 5.0, 40.0, NULL, NULL, 'esp32', NULL, NULL, NULL, NULL, NULL, 'fog');"
    )
    old.close()
    db = Database(path)
    db = Database(path)
    stored = [dict(row) for row in db.query("SELECT * FROM sensor_readings")]
    assert [(row["soil_moisture"], row["sensor_faults"]) for row in stored] == [(40.0, None)]


def test_power_arch_and_tls_are_stored(app):
    assert feed(app, "power", power(arch="cloud", tls=True)) == "ok"
    row = rows(app, "power_readings")[0]
    assert (row["arch"], row["tls"]) == ("cloud", 1)


def test_heartbeat_and_nodewatch_fields_are_stored(app):
    assert feed(app, "status", status(node="n1", uptime_s=120.5, buffer_len=2, wifi_rssi=-60)) == "ok"
    assert feed(app, "status", status(node="nodewatch", event="node_lost", target="n2")) == "ok"
    by_node = {r["node"]: r for r in rows(app, "node_status")}
    assert (by_node["n1"]["uptime_s"], by_node["n1"]["buffer_len"], by_node["n1"]["wifi_rssi"]) == (120.5, 2, -60)
    assert (by_node["nodewatch"]["event"], by_node["nodewatch"]["target"]) == ("node_lost", "n2")


@pytest.mark.parametrize("node", ["router", "fieldfog", "hub", "n1", "n2", "nodewatch", "gateway-fog",
                                  "gateway-edge1", "decision-cloud"])
def test_status_node_names_from_the_names_table(app, node):
    assert feed(app, "status", status(node=node)) == "ok"


def test_two_nodewatch_events_with_one_timestamp_are_both_kept(app):
    assert feed(app, "status", status(node="nodewatch", event="node_lost", target="n1")) == "ok"
    assert feed(app, "status", status(node="nodewatch", event="node_lost", target="n2")) == "ok"
    assert feed(app, "status", status(node="nodewatch", event="node_lost", target="n2")) == "duplicate"
    assert len(rows(app, "node_status")) == 2


def test_duplicates_are_found_by_msg_id_not_by_timestamp(app):
    assert feed(app, "sensor", sensor(ts=NOW - 10, msg_id="same")) == "ok"
    assert feed(app, "sensor", sensor(ts=NOW - 9, msg_id="same")) == "duplicate"
    assert feed(app, "sensor", sensor(ts=NOW - 10, msg_id="other")) == "ok"
    assert len(rows(app, "sensor_readings")) == 2


def test_same_msg_id_on_two_devices_is_kept(app):
    assert feed(app, "sensor", sensor(device="n1", msg_id="same")) == "ok"
    assert feed(app, "sensor", sensor(device="n2", msg_id="same")) == "ok"


def test_old_readings_are_not_rejected(app):
    assert feed(app, "sensor", sensor(ts=NOW - 7 * 86400)) == "ok"


def test_result_from_a_long_outage_is_accepted(app):
    message = {**result(msg_id="long"), "t_sensor": NOW - 7200}
    assert feed(app, "results", message) == "ok"
    assert app.state.db.query("SELECT ts FROM messages WHERE msg_id = 'long'")[0]["ts"] == message["t_sensor"]


def test_result_is_stored_without_derived_values(app):
    message = result(t_sensor=NOW - 1.0)
    feed(app, "results", message)
    row = rows(app, "messages")[0]
    assert "latency_ms" not in row.keys()
    assert row["ts"] == message["t_sensor"]


@pytest.mark.parametrize("kind", sorted(VALID))
def test_future_timestamp_rejected(app, kind):
    message, key = VALID[kind]
    if kind == "results":
        message = {**message, "t_actuator": NOW + 301}
    else:
        message = {**message, "ts": NOW + 301}
    assert handle(app, schema.topic_for(kind, key), message) == "future_ts"


@pytest.mark.parametrize("topic,payload,code", [
    ("other/sensors/dev-1", sensor(), "bad_topic"),
    ("agri/unknown/dev-1", sensor(), "bad_topic"),
    ("agri/sensors", sensor(), "bad_topic"),
    ("agri/sensors/dev-1/extra", sensor(), "bad_topic"),
    ("agri/sensors/dev-2", sensor(), "id_mismatch"),
    ("agri/status/other", status(), "id_mismatch"),
    ("agri/results/cloud", result(arch="fog"), "id_mismatch"),
    ("agri/sensors/dev-1", "{not json", "bad_json"),
    ("agri/sensors/dev-1", "[1, 2]", "not_object"),
    ("agri/sensors/dev-1", '{"soil_moisture": NaN}', "bad_json"),
    ("agri/sensors/dev-1", b"\xff\xfe", "bad_json"),
    ("agri/sensors/dev-1", "x" * (16 * 1024 + 1), "too_large"),
])
def test_invalid_messages_are_skipped_and_counted(app, topic, payload, code):
    assert handle(app, topic, payload) == code
    assert app.state.stats.snapshot()["rejected"] == {code: 1}
    assert rows(app, "sensor_readings") == []


def test_topic_classes_stay_bounded():
    assert topic_class("agri/sensors/vs-edge1-0001") == "agri/sensors/+"
    assert topic_class("agri/cmd/n1") == "agri/cmd/+"
    assert topic_class("evil/<script>/x") == "other"
    assert topic_class("agri/sensors/a/b") == "other"


def test_storage_error_is_reported_not_raised(app, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(app.state.db, "insert", fail)
    assert feed(app, "sensor", sensor()) == "storage_error"
