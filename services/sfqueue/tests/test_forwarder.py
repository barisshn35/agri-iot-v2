import json
import os
import threading
import time

import pytest
from conftest import bodies, run_for

from agri_common import schema
from agri_common.config import ConfigError, Env
from agri_common.testing import FakeBroker, FakeClock
from sfqueue import LOST, QUEUED, SENT, SFConfig, StoreAndForward


def message(i):
    return f"m{i}".encode()


def test_online_sends_directly(make_sf, broker):
    sf, _ = make_sf()
    assert sf.publish("agri/sensors/a", message(0)).outcome == SENT
    assert bodies(broker) == [message(0)]
    assert sf.queue_len == 0


def test_outage_queues_then_drains_in_order(make_sf, broker, clock):
    sf, client = make_sf()
    sf.publish("agri/sensors/a", message(0))
    client.drop()
    outcomes = [sf.publish("agri/sensors/a", message(i)).outcome for i in range(1, 21)]
    assert set(outcomes) == {QUEUED} and sf.queue_len == 20
    assert sf.metrics.value("sf_queue_length") == 20
    run_for(sf, clock, 1.0)
    assert bodies(broker) == [message(0)]
    client.reconnect()
    run_for(sf, clock, 1.0)
    assert bodies(broker) == [message(i) for i in range(21)]
    assert sf.queue_len == 0 and sf.metrics.value("sf_queue_length") == 0
    assert sf.metrics.value("sf_drained_messages_total") == 20


def test_new_messages_follow_the_backlog_during_a_drain(make_sf, broker, clock):
    sf, client = make_sf(drain_rate=20.0)
    client.drop()
    for i in range(30):
        sf.publish("agri/sensors/a", message(i))
    client.reconnect()
    next_message = [30]

    def live(_now):
        if next_message[0] < 40:
            assert sf.publish("agri/sensors/a", message(next_message[0])).outcome == QUEUED
            next_message[0] += 1

    run_for(sf, clock, 0.5, live=live)
    run_for(sf, clock, 5.0)
    assert bodies(broker) == [message(i) for i in range(40)]
    assert sf.publish("agri/sensors/a", message(40)).outcome == SENT


def test_drain_seconds_measures_link_up_to_empty_queue(make_sf, clock):
    sf, client = make_sf(drain_rate=10.0)
    assert sf.metrics.value("sf_drain_seconds") == 0
    client.drop()
    for i in range(20):
        sf.publish("agri/sensors/a", message(i))
    clock.advance(100.0)
    client.reconnect()
    run_for(sf, clock, 4.0)
    assert sf.queue_len == 0
    assert 1.5 <= sf.metrics.value("sf_drain_seconds") <= 2.5
    assert sf.metrics.value("sf_drains_total") == 1


def test_outage_without_backlog_does_not_touch_drain_seconds(make_sf, clock):
    sf, client = make_sf()
    client.drop()
    client.reconnect()
    run_for(sf, clock, 1.0)
    assert sf.metrics.value("sf_drains_total") == 0


def test_row_kept_until_puback_and_resent_after_reconnect(make_sf, broker, clock):
    sf, client = make_sf()
    client.drop()
    sf.publish("agri/sensors/a", message(0))
    client.reconnect()
    client.lose_next_pubacks()
    run_for(sf, clock, 0.2)
    assert sf.queue_len == 1
    assert len(bodies(broker)) == 1
    client.drop()
    client.reconnect()
    run_for(sf, clock, 0.2)
    assert sf.queue_len == 0
    assert bodies(broker) == [message(0), message(0)]


def test_inflight_timeout_resends(make_sf, broker, clock):
    sf, client = make_sf(inflight_timeout_s=5.0)
    client.drop()
    sf.publish("agri/sensors/a", message(0))
    client.reconnect()
    client.lose_next_pubacks()
    run_for(sf, clock, 1.0)
    assert len(bodies(broker)) == 1
    run_for(sf, clock, 5.0)
    assert len(bodies(broker)) == 2
    assert sf.queue_len == 0


def test_blackhole_window_is_not_lost(make_sf, broker, clock):
    sf, client = make_sf()
    client.set_blackhole(True)
    assert sf.publish("agri/sensors/a", message(0), 1).outcome == SENT
    assert bodies(broker) == []
    client.drop()
    sf.publish("agri/sensors/a", message(1))
    client.reconnect()
    run_for(sf, clock, 0.5)
    assert bodies(broker) == [message(0), message(1)]


def test_off_mode_loses_counts_and_creates_no_database(make_sf, broker, tmp_path):
    path = tmp_path / "off.db"
    sf, client = make_sf(enabled=False, db_path=str(path))
    assert sf.metrics.value("sf_store_enabled") == 0
    assert sf.publish("agri/sensors/a", message(0)).outcome == SENT
    client.drop()
    assert sf.publish("agri/sensors/a", message(1)).outcome == LOST
    client.reconnect()
    assert sf.publish("agri/sensors/a", message(2)).outcome == SENT
    assert sf.tick() == 0
    assert bodies(broker) == [message(0), message(2)]
    assert sf.metrics.value("sf_lost_messages_total") == 1
    assert sf.metrics.value("sf_queue_length") == 0
    assert not path.exists()


def test_on_mode_reports_store_enabled(make_sf):
    sf, _ = make_sf()
    assert sf.metrics.value("sf_store_enabled") == 1


def test_size_limit_drops_oldest_and_counts(make_sf, broker, clock):
    sf, client = make_sf(max_messages=3)
    client.drop()
    for i in range(5):
        assert sf.publish("agri/sensors/a", message(i)).outcome == QUEUED
    assert sf.metrics.value("sf_dropped_messages_total") == 2
    client.reconnect()
    run_for(sf, clock, 0.5)
    assert bodies(broker) == [message(2), message(3), message(4)]


def test_drain_rate_limit(make_sf, broker, clock):
    sf, client = make_sf(drain_rate=10.0)
    client.drop()
    for i in range(50):
        sf.publish("agri/sensors/a", message(i))
    client.reconnect()
    run_for(sf, clock, 2.0)
    assert 15 <= len(bodies(broker)) <= 25


def test_max_inflight_limit(make_sf, broker, clock):
    sf, client = make_sf(max_inflight=5, drain_rate=1000.0)
    client.drop()
    for i in range(20):
        sf.publish("agri/sensors/a", message(i))
    client.reconnect()
    client.lose_next_pubacks(100)
    run_for(sf, clock, 1.0)
    assert len(bodies(broker)) == 5


def test_status_is_valid_qos1_and_periodic(make_sf, broker, clock):
    sf, client = make_sf(status_interval_s=5.0)
    run_for(sf, clock, 16.0)
    statuses = broker.messages("agri/status/gw-fog")
    assert len(statuses) == 4
    assert all(m.qos == 1 for m in statuses)
    body = schema.parse("status", statuses[0].payload)
    assert body["node"] == "gw-fog" and body["wan_state"] == "up" and body["queue_len"] == 0


def test_status_skipped_while_disconnected_and_reports_backlog(make_sf, broker, clock):
    sf, client = make_sf(status_interval_s=5.0)
    client.drop()
    sf.publish("agri/sensors/a", message(0))
    run_for(sf, clock, 6.0)
    assert broker.messages("agri/status/+") == []
    client.reconnect()
    client.lose_next_pubacks(1)
    run_for(sf, clock, 0.05)
    assert json.loads(broker.messages("agri/status/+")[0].payload)["queue_len"] == 1


def test_restart_delivers_backlog(tmp_path):
    path = str(tmp_path / "restart.db")
    clock = FakeClock()
    first_broker = FakeBroker()
    first_client = first_broker.client("pub")
    first = StoreAndForward(first_client, SFConfig(db_path=path), clock=clock)
    first_client.drop()
    for i in range(10):
        first.publish("agri/sensors/a", message(i))
    first.close()
    broker = FakeBroker()
    second = StoreAndForward(broker.client("pub"), SFConfig(db_path=path), clock=clock)
    assert second.queue_len == 10
    run_for(second, clock, 0.5)
    assert bodies(broker) == [message(i) for i in range(10)]
    assert second.metrics.value("sf_drains_total") == 1
    second.close()


def test_publish_after_close_is_counted_lost(make_sf):
    sf, _ = make_sf()
    sf.close()
    assert sf.publish("agri/sensors/a", message(0)).outcome == LOST
    assert sf.oldest_age() == 0.0
    sf.close()


def test_background_thread_and_concurrent_publishers(tmp_path, broker):
    client = broker.client("pub")
    sf = StoreAndForward(client, SFConfig(db_path=str(tmp_path / "t.db"), status_interval_s=3600.0))
    sf.start()
    client.drop()

    def worker(n):
        for i in range(200):
            sf.publish(f"agri/sensors/d{n}", f"{n}-{i}".encode())

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    client.reconnect()
    deadline = time.monotonic() + 10
    while sf.queue_len and time.monotonic() < deadline:
        time.sleep(0.02)
    sf.stop()
    payloads = bodies(broker)
    assert sorted(payloads) == sorted(f"{n}-{i}".encode() for n in range(4) for i in range(200))
    for n in range(4):
        mine = [p for p in payloads if p.startswith(f"{n}-".encode())]
        assert mine == [f"{n}-{i}".encode() for i in range(200)]


def test_config_from_env():
    env = Env({"SF_DB_PATH": "/data/x.db", "SF_MAX_MESSAGES": "5", "SF_DRAIN_RATE": "7.5", "SF_SQLITE_SYNC": "FULL"})
    config = SFConfig.from_env(env, "gw-1", True)
    assert config.db_path == "/data/x.db" and config.max_messages == 5 and config.drain_rate == 7.5
    assert config.sqlite_sync == "full" and config.node == "gw-1" and config.enabled is True


@pytest.mark.parametrize("name, value", [("SF_MAX_MESSAGES", "0"), ("SF_DRAIN_RATE", "0"), ("SF_SQLITE_SYNC", "x")])
def test_config_rejects_bad_values(name, value):
    with pytest.raises(ConfigError):
        SFConfig.from_env(Env({name: value}), "n", True)


def test_default_drain_rate_exceeds_the_largest_fleet_rate():
    assert SFConfig().drain_rate > 1000


def test_database_file_exists_when_on(tmp_path, broker):
    path = tmp_path / "sub" / "on.db"
    sf = StoreAndForward(broker.client("pub"), SFConfig(db_path=str(path)))
    assert os.path.exists(path)
    sf.close()
