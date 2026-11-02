from types import SimpleNamespace

import paho.mqtt.client as mqtt
import pytest

from agri_common.config import MqttSettings
from agri_common.mqtt import MqttClient


class StubPaho:
    def __init__(self, **kwargs):
        self.init = kwargs
        self.published = []
        self.subscribed = []
        self.rc = mqtt.MQTT_ERR_SUCCESS
        self.next_mid = 0
        self.reconnect_delay = None
        self.auth = None
        self.tls_context = None

    def username_pw_set(self, user, password):
        self.auth = (user, password)

    def tls_set_context(self, context):
        self.tls_context = context

    def reconnect_delay_set(self, min_delay, max_delay):
        self.reconnect_delay = (min_delay, max_delay)

    def max_inflight_messages_set(self, value):
        pass

    def max_queued_messages_set(self, value):
        pass

    def subscribe(self, topic_filter, qos):
        self.subscribed.append((topic_filter, qos))

    def publish(self, topic, payload, qos=0):
        self.next_mid += 1
        self.published.append((topic, payload, qos))
        return SimpleNamespace(rc=self.rc, mid=self.next_mid)


OK = SimpleNamespace(is_failure=False)
REFUSED = SimpleNamespace(is_failure=True)


@pytest.fixture
def client():
    return MqttClient(MqttSettings(host="h", client_id="c1"), paho_factory=StubPaho)


def test_persistent_session_and_backoff_from_one_to_sixty_seconds(client):
    assert client.client.init["clean_session"] is False
    assert client.client.init["client_id"] == "c1"
    assert client.client.reconnect_delay == (1, 60)


def test_real_paho_client_accepts_the_settings():
    client = MqttClient(MqttSettings(host="h", client_id="c1", user="u", password="p"))
    assert client.is_connected() is False


def test_tls_context_is_set():
    client = MqttClient(MqttSettings(host="h", client_id="c1", tls=True), paho_factory=StubPaho)
    assert client.client.tls_context is not None


def test_publish_while_disconnected_never_reaches_paho(client):
    assert client.publish("t", b"x") is False
    assert client.client.published == []


def test_subscriptions_are_restored_on_every_connect(client):
    client.subscribe("a/+", 1, lambda t, p: None)
    assert client.client.subscribed == []
    client._on_connect(client.client, None, None, OK)
    client._on_disconnect(client.client, None, None, OK)
    client._on_connect(client.client, None, None, OK)
    assert client.client.subscribed == [("a/+", 1), ("a/+", 1)]


def test_refused_connect_stays_disconnected(client):
    client._on_connect(client.client, None, None, REFUSED)
    assert client.is_connected() is False


def test_ack_callback_runs_on_puback_also_when_early(client):
    client._on_connect(client.client, None, None, OK)
    acks = []
    assert client.publish("t", b"x", 1, on_ack=lambda: acks.append("late"))
    assert acks == []
    client._on_publish(client.client, None, 1)
    assert acks == ["late"]
    client._on_publish(client.client, None, 2)
    assert client.publish("t", b"y", 1, on_ack=lambda: acks.append("early"))
    assert acks == ["late", "early"]


def test_queue_full_is_not_accepted(client):
    client._on_connect(client.client, None, None, OK)
    client.client.rc = mqtt.MQTT_ERR_QUEUE_SIZE
    assert client.publish("t", b"x") is False


def test_handler_exception_does_not_escape(client):
    seen = []

    def broken(topic, payload):
        seen.append(topic)
        raise RuntimeError("boom")

    client.subscribe("a/#", 1, broken)
    client._on_message(client.client, None, SimpleNamespace(topic="a/b", payload=b"x"))
    client._on_message(client.client, None, SimpleNamespace(topic="z", payload=b"x"))
    assert seen == ["a/b"]


def test_connection_listeners(client):
    states = []
    client.add_connection_listener(states.append)
    client._on_connect(client.client, None, None, OK)
    client._on_disconnect(client.client, None, None, OK)
    assert states == [True, False]
