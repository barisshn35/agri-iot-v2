import json
from pathlib import Path

import pytest
from agri_common import schema
from agri_common.config import ConfigError, MqttSettings
from agri_common.testing import FakeBroker, FakeClock

from nodewatch.config import Config, load_config
from nodewatch.metrics import Metrics
from nodewatch.service import EVENT_TOPIC, HEARTBEAT_FILTER, Watcher

ENV = {"MQTT_HOST": "mosquitto", "MQTT_USER": "nodewatch", "MQTT_PASSWORD": "pw"}
REPO = Path(__file__).resolve().parents[3]


def heartbeat(node="n1", ts=1_760_000_000.0, **changes):
    message = {"node": node, "ts": ts, "wan_state": "up", "queue_len": 0, "uptime_s": 5.0, "buffer_len": 0, "wifi_rssi": -60.0}
    message.update(changes)
    return message


class Rig:
    def __init__(self, interval_s=10.0, missed=3, targets=("n1", "n2")):
        self.clock = FakeClock()
        self.broker = FakeBroker("hub")
        config = Config("hub", tuple(targets), interval_s, missed, MqttSettings(host="mosquitto", client_id="nodewatch-hub", clean_session=True))
        self.client = self.broker.client("nodewatch-hub", True)
        self.metrics = Metrics()
        self.watcher = Watcher(config, self.client, self.metrics, wall=self.clock, monotonic=self.clock.now)
        self.watcher.start()
        self.watcher.on_connection(True)

    def beat(self, node="n1", **changes):
        self.broker.inject(f"raw/agri/status/{node}", heartbeat(node, ts=self.clock(), **changes), sender=node)

    def advance(self, seconds, step=1.0, beat=()):
        elapsed = 0.0
        while elapsed < seconds:
            self.clock.advance(step)
            elapsed += step
            for node in beat:
                if int(self.clock.now()) % 10 == 0:
                    self.beat(node)
            self.watcher.tick()

    def events(self):
        return self.broker.payloads(EVENT_TOPIC)

    def up(self, target):
        return self.metrics.value("nodewatch_node_up", target=target)


@pytest.fixture
def rig():
    return Rig()


def test_subscribes_to_raw_status_only(rig):
    assert set(rig.client.filters) == {HEARTBEAT_FILTER}


def test_healthy_nodes_raise_no_event(rig):
    rig.beat("n1")
    rig.beat("n2")
    rig.advance(300, beat=("n1", "n2"))
    assert rig.events() == []
    assert rig.up("n1") == 1 and rig.up("n2") == 1


def test_lost_after_exactly_n_missed_heartbeats(rig):
    rig.beat("n2")
    rig.beat("n1")
    rig.advance(29, beat=("n1",))
    assert rig.events() == []
    rig.advance(1, beat=("n1",))
    assert [(e["event"], e["target"]) for e in rig.events()] == [("node_lost", "n2")]
    assert rig.up("n2") == 0 and rig.up("n1") == 1


def test_threshold_and_interval_are_configurable():
    rig = Rig(interval_s=2.0, missed=5)
    rig.beat("n1")
    rig.beat("n2")
    rig.advance(9)
    assert rig.events() == []
    rig.advance(1)
    assert {e["target"] for e in rig.events()} == {"n1", "n2"}


def test_return_raises_node_back_once(rig):
    rig.beat("n1")
    rig.beat("n2")
    rig.advance(40, beat=("n1",))
    rig.beat("n2")
    rig.beat("n2")
    assert [(e["event"], e["target"]) for e in rig.events()] == [("node_lost", "n2"), ("node_back", "n2")]
    assert rig.up("n2") == 1


def test_lost_is_raised_once_per_loss(rig):
    rig.beat("n1")
    rig.beat("n2")
    rig.advance(120, beat=("n1",))
    assert len([e for e in rig.events() if e["event"] == "node_lost"]) == 1


def test_events_follow_the_message_contract(rig):
    rig.beat("n1")
    rig.beat("n2")
    rig.advance(40, beat=("n1",))
    rig.beat("n2")
    messages = rig.broker.messages(EVENT_TOPIC)
    assert len(messages) == 2
    for message in messages:
        parsed = schema.parse("status", message.payload)
        assert parsed["node"] == "nodewatch"
        assert parsed["wan_state"] == "up" and parsed["queue_len"] == 0
        assert message.qos == 1
    assert schema.split_topic(EVENT_TOPIC, "agri") == ("status", "nodewatch")


def test_event_time_is_the_detection_time(rig):
    rig.beat("n1")
    rig.beat("n2")
    rig.advance(30, beat=("n1",))
    assert rig.events()[0]["ts"] == pytest.approx(rig.clock(), abs=0.001)


def test_metric_is_zero_until_the_first_heartbeat(rig):
    assert rig.up("n1") == 0
    rig.beat("n1")
    assert rig.up("n1") == 1


def test_node_never_seen_is_reported_lost_and_back(rig):
    rig.advance(30)
    assert {(e["event"], e["target"]) for e in rig.events()} == {("node_lost", "n1"), ("node_lost", "n2")}
    rig.beat("n1")
    assert rig.events()[-1]["event"] == "node_back"


def test_first_heartbeat_inside_the_limit_raises_no_event(rig):
    rig.advance(29)
    rig.beat("n1")
    rig.beat("n2")
    assert rig.events() == []


@pytest.mark.parametrize(
    "topic,payload,reason",
    [
        ("raw/agri/status/n1", b"{not json", None),
        ("raw/agri/status/n1", json.dumps(heartbeat("n1", extra=1)).encode(), None),
        ("raw/agri/status/n1", json.dumps(heartbeat("n2")).encode(), "node_mismatch"),
        ("raw/agri/status/n1", json.dumps(heartbeat("n1", event="node_lost", target="n2")).encode(), "not_a_heartbeat"),
        ("raw/agri/status/n3", json.dumps(heartbeat("n3")).encode(), "unknown_node"),
    ],
)
def test_bad_messages_do_not_count_as_a_heartbeat(rig, topic, payload, reason):
    rig.broker.inject(topic, payload)
    assert rig.up("n1") == 0
    if reason:
        assert rig.metrics.value("nodewatch_ignored_messages_total", reason=reason) == 1


def test_broker_loss_is_not_a_node_loss(rig):
    rig.beat("n1")
    rig.beat("n2")
    rig.client.drop()
    rig.advance(120)
    assert rig.events() == []
    rig.client.reconnect()
    rig.advance(29)
    assert rig.events() == []


def test_node_gone_during_broker_loss_is_found_after_reconnect(rig):
    rig.beat("n1")
    rig.beat("n2")
    rig.client.drop()
    rig.advance(60)
    rig.client.reconnect()
    rig.advance(30, beat=("n1",))
    assert [(e["event"], e["target"]) for e in rig.events()] == [("node_lost", "n2")]


def test_event_raised_while_publish_fails_is_sent_later(rig):
    rig.beat("n1")
    rig.beat("n2")
    original = rig.client.publish
    rig.client.publish = lambda *args, **kwargs: False
    rig.advance(30, beat=("n1",))
    assert rig.events() == []
    rig.client.publish = original
    rig.watcher.tick()
    assert [(e["event"], e["target"]) for e in rig.events()] == [("node_lost", "n2")]


def test_config_defaults_match_the_firmware_heartbeat():
    config = load_config(ENV)
    assert config.targets == ("n1", "n2")
    assert config.interval_s == 10.0 and config.missed == 3 and config.lost_after_s == 30.0
    assert config.metrics_port == 9112
    assert config.mqtt.client_id == "nodewatch-hub"
    assert config.mqtt.clean_session is True


def test_config_reads_variables():
    config = load_config({**ENV, "NODE_ID": "h2", "NODEWATCH_TARGETS": "a, b", "NODEWATCH_INTERVAL_S": "5", "NODEWATCH_MISSED": "2"})
    assert (config.targets, config.lost_after_s, config.mqtt.client_id) == (("a", "b"), 10.0, "nodewatch-h2")


@pytest.mark.parametrize(
    "change",
    [
        {"NODEWATCH_MISSED": "0"},
        {"NODEWATCH_MISSED": "x"},
        {"NODEWATCH_INTERVAL_S": "0"},
        {"NODEWATCH_TARGETS": ","},
        {"NODEWATCH_TARGETS": "a,a"},
        {"NODEWATCH_TARGETS": "bad name"},
        {"MQTT_HOST": ""},
    ],
)
def test_bad_configuration_is_refused(change):
    with pytest.raises(ConfigError):
        load_config({**ENV, **change})


def test_compose_gives_every_variable_the_service_reads():
    text = (REPO / "infra" / "compose" / "hub" / "docker-compose.yml").read_text(encoding="utf-8")
    block = text.split("  nodewatch:\n", 1)[1].split("\n  mosquitto-exporter:", 1)[0]
    for name in ("NODE_ID", "MQTT_HOST", "MQTT_PORT", "MQTT_USER", "MQTT_PASSWORD", "METRICS_PORT", "NODEWATCH_TARGETS", "NODEWATCH_INTERVAL_S", "NODEWATCH_MISSED"):
        assert f"      {name}:" in block, name
