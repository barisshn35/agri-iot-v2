import threading

import pytest

from agri_common.config import MqttSettings
from agri_common.testing import FakeBroker, FakeClock, client_factory


def collector(client, topic_filter="#"):
    seen = []
    client.subscribe(topic_filter, 1, lambda t, p: seen.append((t, p)))
    return seen


@pytest.mark.parametrize(
    "topic_filter, topic, matches",
    [
        ("a/+/c", "a/b/c", True),
        ("a/+/c", "a/b/d", False),
        ("a/#", "a/b/c", True),
        ("a/#", "a", True),
        ("+/b", "a/b", True),
        ("a/+", "a/b/c", False),
        ("raw/agri/+/sensors/+", "raw/agri/sensors/n1", False),
    ],
)
def test_wildcards(topic_filter, topic, matches):
    broker = FakeBroker()
    seen = collector(broker.client("sub"), topic_filter)
    broker.client("pub").publish(topic, b"x")
    assert bool(seen) is matches


def test_overlapping_filters_call_each_handler_once_per_delivery():
    broker = FakeBroker()
    sub = broker.client("sub")
    first, second = collector(sub, "a/#"), collector(sub, "a/+")
    broker.inject("a/b", b"x")
    assert len(first) == len(second) == 1
    assert len(sub.received) == 1


def test_publish_when_disconnected_returns_false_and_ack_fires_when_online():
    broker = FakeBroker()
    client = broker.client("pub")
    acks = []
    assert client.publish("t", b"x", 1, on_ack=lambda: acks.append(1))
    assert acks == [1]
    client.drop()
    assert client.publish("t", b"y", 1) is False
    assert [m.payload for m in broker.messages("t")] == [b"x"]


def test_persistent_session_receives_what_was_published_while_offline_in_order():
    broker = FakeBroker()
    sub = broker.client("sub")
    seen = collector(sub, "a/+")
    sub.drop()
    broker.inject("a/1", b"1")
    broker.inject("a/2", b"2")
    assert seen == []
    sub.reconnect()
    assert seen == [("a/1", b"1"), ("a/2", b"2")]


def test_clean_session_loses_what_was_published_while_offline():
    broker = FakeBroker()
    sub = broker.client("sub", clean_session=True)
    seen = collector(sub, "a/+")
    sub.drop()
    broker.inject("a/1", b"1")
    sub.reconnect()
    assert seen == []
    broker.inject("a/2", b"2")
    assert seen == [("a/2", b"2")]


def test_qos0_is_not_queued_for_an_offline_session():
    broker = FakeBroker()
    sub = broker.client("sub")
    seen = collector(sub, "a/+")
    sub.drop()
    broker.inject("a/1", b"1", qos=0)
    sub.reconnect()
    assert seen == []


def test_session_survives_a_new_client_object_with_the_same_id():
    broker = FakeBroker()
    old = broker.client("sub")
    collector(old, "a/+")
    old.drop()
    broker.inject("a/1", b"1")
    new = broker.client("sub")
    assert new.filters == {"a/+": 1}
    seen = collector(new, "a/+")
    new.start()
    assert seen == [("a/1", b"1")]


def test_new_connection_with_same_id_takes_over():
    broker = FakeBroker()
    old = broker.client("same")
    states = []
    old.add_connection_listener(states.append)
    broker.client("same")
    assert states == [False] and old.connected is False


def test_redelivery_duplicates_to_subscribers():
    broker = FakeBroker()
    seen = collector(broker.client("sub"), "a/+")
    broker.duplicate("a/+")
    broker.inject("a/1", b"1")
    broker.inject("b/1", b"2")
    assert seen == [("a/1", b"1"), ("a/1", b"1")]
    assert len(broker.messages("a/+")) == 1


def test_lost_puback_is_retransmitted_on_reconnect_with_dup_flag():
    broker = FakeBroker()
    pub = broker.client("pub")
    acks = []
    pub.lose_next_pubacks()
    assert pub.publish("t", b"x", 1, on_ack=lambda: acks.append(1))
    assert acks == []
    pub.drop()
    pub.reconnect()
    assert acks == [1]
    assert [m.dup for m in broker.messages("t")] == [False, True]


def test_blackhole_accepts_then_delivers_after_reconnect():
    broker = FakeBroker()
    seen = collector(broker.client("sub"), "t")
    pub = broker.client("pub")
    pub.set_blackhole(True)
    acks = []
    assert pub.publish("t", b"x", 1, on_ack=lambda: acks.append(1))
    assert pub.publish("t", b"zero", 0)
    assert seen == [] and acks == []
    pub.drop()
    pub.reconnect()
    assert seen == [("t", b"x")] and acks == [1]


def test_delivery_order_is_breadth_first():
    broker = FakeBroker()
    order = []
    responder = broker.client("responder")
    responder.subscribe("a", 1, lambda t, p: (order.append("responder"), responder.publish("b", b"")))
    observer = broker.client("observer")
    observer.subscribe("a", 1, lambda t, p: order.append("observer-a"))
    observer.subscribe("b", 1, lambda t, p: order.append("observer-b"))
    broker.inject("a", b"")
    assert order == ["responder", "observer-a", "observer-b"]


def test_concurrent_publishers_lose_nothing():
    broker = FakeBroker()
    seen = collector(broker.client("sub"), "t/#")

    def worker(n):
        client = broker.client(f"pub{n}")
        for i in range(500):
            client.publish(f"t/{n}", str(i).encode())

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(seen) == 2000


def test_connection_listener_and_resubscribe_after_clean_reconnect():
    broker = FakeBroker()
    sub = broker.client("sub", clean_session=True)
    states = []
    sub.add_connection_listener(states.append)
    seen = collector(sub, "x")
    sub.drop()
    sub.reconnect()
    broker.inject("x", b"1")
    assert states == [False, True] and seen == [("x", b"1")]


def test_client_factory_uses_host_to_choose_the_broker():
    fog, cloud = FakeBroker("fog"), FakeBroker("cloud")
    build = client_factory({"fog": fog, "cloud": cloud})
    client = build(MqttSettings(host="cloud", client_id="x"))
    client.publish("t", b"1")
    assert len(cloud.messages()) == 1 and not fog.messages()


def test_fake_clock():
    clock = FakeClock()
    start = clock()
    assert clock.advance(2.5) == start + 2.5
    assert clock.now() == 2.5 and clock.wall() == start + 2.5
