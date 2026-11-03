import json
from pathlib import Path

import pytest
from agri_common.config import ConfigError, MqttSettings
from agri_common.schema import topic_for
from agri_common.testing import FakeBroker, client_factory

from app.config import load_settings
from app.db import Database
from app.ingest import IngestStats, Ingestor
from app.mqtt_client import TOPICS, build_subscriptions

from .conftest import NOW, Clock, actuator, anomaly, command, power, result, sensor, status

BASE_ENV = {"SESSION_SECRET": "x" * 40}
FOG_ENV = {"FOG_MQTT_HOST": "10.20.0.12", "FOG_MQTT_PORT": "1884", "FOG_MQTT_USER": "monitor",
           "FOG_MQTT_PASSWORD": "pw-fog"}
CLOUD_ENV = {"CLOUD_MQTT_HOST": "10.20.0.11", "CLOUD_MQTT_USER": "monitor", "CLOUD_MQTT_PASSWORD": "pw-cloud"}


@pytest.fixture
def world(tmp_path):
    brokers = {"fog-host": FakeBroker("fog"), "cloud-host": FakeBroker("cloud")}
    settings = load_settings({**BASE_ENV, "CLOUD_MQTT_TLS": "off", "FOG_MQTT_HOST": "fog-host", "FOG_MQTT_USER": "u", "FOG_MQTT_PASSWORD": "p",
                              "CLOUD_MQTT_HOST": "cloud-host", "CLOUD_MQTT_USER": "u", "CLOUD_MQTT_PASSWORD": "p",
                              "DB_PATH": str(tmp_path / "t.db")})
    db = Database(settings.db_path)
    stats = IngestStats()
    ingestor = Ingestor(db, stats, 300, clock=Clock())
    subscriptions = build_subscriptions(settings, ingestor, client_factory(brokers), clock=Clock())
    for subscription in subscriptions:
        subscription.start()
        subscription._on_connection(True)
    return brokers["fog-host"], brokers["cloud-host"], subscriptions, db, stats


def count(db, table):
    return db.query(f"SELECT COUNT(*) AS c FROM {table}")[0]["c"]


def test_both_brokers_are_configured_with_their_own_client_ids():
    settings = load_settings({**BASE_ENV, **FOG_ENV, **CLOUD_ENV})
    assert settings.fog.client_id == "monitor-fog" and settings.cloud.client_id == "monitor-cloud"
    assert settings.fog.port == 1884 and settings.fog.tls is False
    assert settings.cloud.port == 8883 and settings.cloud.tls is True
    assert settings.fog.clean_session and settings.cloud.clean_session


def test_passwords_never_appear_in_repr():
    settings = load_settings({**BASE_ENV, **FOG_ENV, **CLOUD_ENV})
    assert "pw-fog" not in repr(settings) and "pw-cloud" not in repr(settings) and "x" * 40 not in repr(settings)


def test_unset_broker_stays_off():
    settings = load_settings(BASE_ENV)
    assert settings.fog is None and settings.cloud is None and settings.hub is None
    assert build_subscriptions(settings, None) == []


@pytest.mark.parametrize("prefix", ["FOG_MQTT_", "CLOUD_MQTT_", "HUB_MQTT_"])
def test_host_without_credentials_is_an_error(prefix):
    with pytest.raises(ConfigError, match=prefix):
        load_settings({**BASE_ENV, f"{prefix}HOST": "broker"})


def test_missing_ca_file_is_an_error(tmp_path):
    env = {**BASE_ENV, **CLOUD_ENV, "CLOUD_MQTT_CA_FILE": str(tmp_path / "ca.crt")}
    with pytest.raises(ConfigError, match="CLOUD_MQTT_CA_FILE"):
        load_settings(env)
    (tmp_path / "ca.crt").write_text("placeholder", encoding="utf-8")
    assert load_settings(env).cloud.ca_file == str(tmp_path / "ca.crt")


def test_invalid_flag_is_an_error_not_plain_text():
    with pytest.raises(ConfigError, match="CLOUD_MQTT_TLS"):
        load_settings({**BASE_ENV, **CLOUD_ENV, "CLOUD_MQTT_TLS": "ture"})
    with pytest.raises(ConfigError, match="COOKIE_SECURE"):
        load_settings({**BASE_ENV, "COOKIE_SECURE": "maybe"})


def test_all_topics_are_subscribed_at_qos_1_on_both_brokers(world):
    fog, cloud, subscriptions, _, _ = world
    assert len(subscriptions) == 2
    for broker, client_id in ((fog, "monitor-fog"), (cloud, "monitor-cloud")):
        assert broker.sessions[client_id].filters == {topic: 1 for topic in TOPICS}


def test_all_kinds_arrive_from_each_broker(world):
    fog, cloud, _, db, stats = world
    messages = [("sensor", "d", sensor(device="d")), ("actuator", "d", actuator(device="d")),
                ("anomaly", "d", anomaly(device="d")), ("power", "d", power(device="d")),
                ("status", "n1", status(node="n1")), ("results", "fog", result()), ("cmd", "d", command())]
    for kind, key, message in messages:
        fog.inject(topic_for(kind, key), json.dumps(message))
    assert stats.snapshot()["accepted"] == {"fog": 7, "cloud": 0, "hub": 0}
    for table in ("sensor_readings", "actuator_events", "anomalies", "power_readings", "node_status", "messages",
                  "commands"):
        assert count(db, table) == 1
        assert db.query(f"SELECT broker FROM {table}")[0]["broker"] == "fog"


def test_same_message_from_both_brokers_is_stored_once(world):
    fog, cloud, _, db, stats = world
    payload = json.dumps(result(msg_id="both"))
    cloud.inject("agri/results/fog", payload)
    fog.inject("agri/results/fog", payload)
    assert count(db, "messages") == 1
    assert db.query("SELECT broker FROM messages")[0]["broker"] == "cloud"
    snapshot = stats.snapshot()
    assert snapshot["accepted"] == {"fog": 0, "cloud": 1, "hub": 0}
    assert snapshot["duplicates"] == {"fog": 1, "cloud": 0, "hub": 0}


def test_qos1_redelivery_is_stored_once(world):
    fog, _, _, db, stats = world
    fog.duplicate("agri/sensors/+", copies=2)
    fog.inject("agri/sensors/d", json.dumps(sensor(device="d")))
    assert count(db, "sensor_readings") == 1
    assert stats.snapshot()["duplicates"]["fog"] == 2


def test_one_broker_down_does_not_stop_the_other(world):
    fog, cloud, subscriptions, db, stats = world
    cloud.sessions["monitor-cloud"].drop()
    snapshot = stats.snapshot()["brokers"]
    assert snapshot["cloud"]["connected"] is False and snapshot["fog"]["connected"] is True
    fog.inject("agri/sensors/d", json.dumps(sensor(device="d")))
    assert count(db, "sensor_readings") == 1


def test_reconnect_counts_and_resubscribes(world):
    _, cloud, _, db, stats = world
    client = cloud.sessions["monitor-cloud"]
    client.drop()
    client.reconnect()
    snapshot = stats.snapshot()["brokers"]["cloud"]
    assert snapshot["connected"] is True and snapshot["reconnects"] == 1
    assert snapshot["last_connect"] == NOW and snapshot["last_disconnect"] == NOW
    cloud.inject("agri/sensors/d", json.dumps(sensor(device="d")))
    assert count(db, "sensor_readings") == 1


def test_panel_does_not_hold_a_broker_queue_while_away(world):
    _, cloud, _, db, _ = world
    client = cloud.sessions["monitor-cloud"]
    assert client.clean_session is True
    client.drop()
    cloud.inject("agri/sensors/d", json.dumps(sensor(device="d")))
    assert len(client.offline) == 0


def test_status_endpoint_reports_each_broker(auth_client, app):
    body = auth_client.get("/api/ingest/status").json()
    assert set(body["brokers"]) == {"fog", "cloud", "hub"}
    assert body["configured"] == {"fog": False, "cloud": False, "hub": False}
    assert body["accepted"] == {"fog": 0, "cloud": 0, "hub": 0}
    assert body["gate"] == {"connected": False, "allowed": False, "brokers": {"fog": False, "cloud": False, "hub": False}}


def test_settings_type_is_the_shared_one():
    settings = load_settings({**BASE_ENV, **FOG_ENV})
    assert isinstance(settings.fog, MqttSettings)


def test_monitor_has_no_second_schema_copy():
    app_dir = Path(__file__).resolve().parent.parent / "app"
    assert not (app_dir / "schemas.py").exists()
    assert "pydantic" not in (app_dir / "ingest.py").read_text(encoding="utf-8")
