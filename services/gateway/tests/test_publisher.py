import pytest
from conftest import CLOUD, CLOUD_ENV, FOG, sensor

from gateway.config import ConfigError, load_config


def reading(h, n):
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor(msg_id=f"m{n}", arch="cloud"))


@pytest.mark.parametrize("requested, effective, enabled", [("auto", "sf_queue", 1), ("sf_queue", "sf_queue", 1), ("direct", "direct", 0)])
def test_metrics_report_the_effective_publisher(make_harness, requested, effective, enabled):
    h = make_harness(GATEWAY_PUBLISHER=requested)
    assert h.metric("gw_info", placement="fog", publisher=effective) == 1
    assert h.metric("sf_store_enabled") == enabled
    assert h.metric("sf_queue_length") == 0
    assert h.metric("sf_dropped_messages_total") == 0
    assert h.metric("sf_drain_seconds") == 0
    assert h.gateway.metrics.registry.get_sample_value("gw_info", {"placement": "fog", "publisher": "auto"}) is None


def test_unknown_publisher_is_refused():
    with pytest.raises(ConfigError):
        load_config({"PLACEMENT": "fog", "MQTT_HOST": FOG, "GATEWAY_PUBLISHER": "kafka"})


def test_sf_queue_keeps_order_through_an_outage(make_harness):
    h = make_harness(**CLOUD_ENV)
    reading(h, 0)
    h.target.drop()
    for n in range(1, 6):
        reading(h, n)
    assert h.metric("gw_routed_messages_total", kind="sensor", outcome="queued") == 5
    assert h.metric("sf_queue_length") == 5
    h.target.reconnect()
    h.clock.advance(1.0)
    h.gateway.publisher.tick()
    assert [m.json()["msg_id"] for m in h.cloud.messages("agri/sensors/+")] == [f"m{n}" for n in range(6)]
    assert h.metric("sf_queue_length") == 0


def test_direct_loses_what_arrives_during_an_outage_and_counts_it(make_harness, tmp_path):
    db = tmp_path / "direct.db"
    h = make_harness(GATEWAY_PUBLISHER="direct", SF_DB_PATH=str(db), **CLOUD_ENV)
    reading(h, 0)
    h.target.drop()
    reading(h, 1)
    h.target.reconnect()
    reading(h, 2)
    h.gateway.publisher.tick()
    assert [m.json()["msg_id"] for m in h.cloud.messages("agri/sensors/+")] == ["m0", "m2"]
    assert h.metric("gw_routed_messages_total", kind="sensor", outcome="lost") == 1
    assert h.metric("sf_lost_messages_total") == 1
    assert not db.exists()


def test_redelivery_of_a_lost_reading_gets_a_second_chance_in_direct_mode(make_harness):
    h = make_harness(GATEWAY_PUBLISHER="direct", **CLOUD_ENV)
    h.target.drop()
    reading(h, 1)
    h.target.reconnect()
    reading(h, 1)
    assert [m.json()["msg_id"] for m in h.cloud.messages("agri/sensors/+")] == ["m1"]


def test_full_queue_drops_oldest(make_harness):
    h = make_harness(SF_MAX_MESSAGES="2", **CLOUD_ENV)
    h.target.drop()
    for n in range(4):
        reading(h, n)
    assert h.metric("sf_dropped_messages_total") == 2
    h.target.reconnect()
    h.clock.advance(1.0)
    h.gateway.publisher.tick()
    assert [m.json()["msg_id"] for m in h.cloud.messages("agri/sensors/+")] == ["m2", "m3"]


def test_edge_and_fog_share_one_connection(make_harness):
    h = make_harness()
    assert h.gateway.device is h.gateway.target


def test_config_defaults():
    config = load_config({"PLACEMENT": "fog", "MQTT_HOST": FOG})
    assert config.raw_prefix == "raw/agri/+" and config.metrics_port == 9110 and config.publisher == "sf_queue"
    assert config.mqtt.client_id == "gateway-fog" and config.sf.node == "gateway-fog"
    edge = load_config({"PLACEMENT": "edge", "MQTT_HOST": FOG, "EDGE_ID": "edge2"})
    assert edge.raw_prefix == "raw/agri/edge2" and edge.device_filter.patterns == ("vs-edge2-*",)


def test_cloud_defaults_to_tls_on_8883_and_needs_upstream():
    config = load_config({**CLOUD_ENV, "MQTT_HOST": FOG, "UPSTREAM_MQTT_USER": "u", "UPSTREAM_MQTT_PASSWORD": "p", "UPSTREAM_MQTT_CA_FILE": "/c.crt"})
    assert config.upstream.host == CLOUD and config.upstream.port == 8883 and config.upstream.tls is True
    assert config.upstream.ca_file == "/c.crt" and config.upstream.user == "u"
    assert config.upstream.client_id == "gateway-cloud-up"
    assert config.mqtt.tls is False
    with pytest.raises(ConfigError):
        load_config({"PLACEMENT": "cloud", "MQTT_HOST": FOG})


@pytest.mark.parametrize(
    "env",
    [
        {"PLACEMENT": "edge", "MQTT_HOST": FOG},
        {"PLACEMENT": "fog", "MQTT_HOST": FOG, "RAW_PREFIX": "agri"},
        {"PLACEMENT": "fog", "MQTT_HOST": FOG, "RAW_PREFIX": "raw/agri/#"},
        {"PLACEMENT": "fog"},
    ],
)
def test_bad_configuration(env):
    with pytest.raises(ConfigError):
        load_config(env)


def test_link_gauges(make_harness):
    h = make_harness(**CLOUD_ENV)
    assert h.metric("gw_link_up", link="target") == 1
    h.target.drop()
    assert h.metric("gw_link_up", link="target") == 0
    assert h.metric("gw_link_up", link="device") == 1
