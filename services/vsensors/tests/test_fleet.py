import re
from collections import Counter

import pytest
from conftest import PREFIX, readings, run_fleet, settings

from agri_common import schema
from agri_common.testing import FakeBroker, FakeClock
from vsensors.config import ConfigError, load_settings
from vsensors.fleet import Fleet


def test_every_reading_is_valid_qos1_on_the_raw_prefix():
    _, broker, _ = run_fleet(settings(devices=3, duration_s=20))
    messages = broker.messages("#")
    assert messages
    for message in messages:
        assert message.qos == 1
        kind, device = schema.split_topic(message.topic, PREFIX)
        body = schema.parse("sensor", message.payload)
        assert kind == "sensor" and body["device_id"] == device
        assert body["arch"] == "fog" and body["source"] == "virtual"


def test_msg_ids_are_unique_and_carry_run_device_and_sequence():
    _, broker, _ = run_fleet(settings(devices=3, duration_s=20, run_id="run-7"))
    rows = readings(broker)
    ids = [r["msg_id"] for r in rows]
    assert len(ids) == len(set(ids))
    assert "run-7.vs-edge1-0001.0" in ids


def test_timestamps_have_millisecond_resolution():
    _, broker, _ = run_fleet(settings(devices=2, duration_s=10))
    for row in readings(broker):
        assert round(row["ts"], 3) == row["ts"]


def test_same_seed_same_messages_different_seed_different_messages():
    first = [m.payload for m in run_fleet(settings(seed=7, duration_s=30, anomaly_rate=0.1))[1].messages()]
    second = [m.payload for m in run_fleet(settings(seed=7, duration_s=30, anomaly_rate=0.1))[1].messages()]
    third = [m.payload for m in run_fleet(settings(seed=8, duration_s=30, anomaly_rate=0.1))[1].messages()]
    assert first == second and first != third


def test_anomalies_do_not_change_clean_values():
    clean = readings(run_fleet(settings(seed=3, devices=4, duration_s=200))[1])
    dirty = readings(run_fleet(settings(seed=3, devices=4, duration_s=200, anomaly_rate=0.05))[1])
    same = sum(c == d for c, d in zip(clean, dirty))
    assert len(clean) == len(dirty) and same / len(clean) > 0.85


@pytest.mark.parametrize("interval", [1.0, 2.0, 5.0])
def test_rate_within_five_percent(interval):
    devices, duration = 20, 600.0
    summary, broker, _ = run_fleet(settings(devices=devices, interval_s=interval, duration_s=duration))
    expected = devices * duration / interval
    rows = readings(broker)
    assert abs(len(rows) - expected) / expected < 0.05
    per_device = Counter(r["device_id"] for r in rows)
    assert len(per_device) == devices
    assert summary["published"] == len(rows) and summary["skipped_ticks"] == 0


def test_readings_are_spread_not_bursty():
    _, broker, _ = run_fleet(settings(devices=100, duration_s=30))
    buckets = Counter(int(r["ts"] * 2) for r in readings(broker))
    assert max(buckets.values()) < 100 * 0.5 * 2


def test_device_ids_follow_the_naming_rule_for_1000_devices():
    _, broker, fleet = run_fleet(settings(devices=1000, duration_s=3))
    ids = [d.device_id for d in fleet.devices]
    assert len(set(ids)) == 1000
    assert all(re.fullmatch(r"vs-edge1-\d{4}", i) for i in ids)
    assert ids[0] == "vs-edge1-0001" and ids[-1] == "vs-edge1-1000"
    assert {r["device_id"] for r in readings(broker)} == set(ids)


def test_link_down_counts_errors_and_writes_no_label_for_unpublished_reading(labels_file):
    clock = FakeClock()
    broker = FakeBroker()
    client = broker.client("v")
    client.drop()
    fleet = Fleet(settings(devices=3, duration_s=30, anomaly_rate=0.5, labels_path=labels_file), client, clock=clock)
    fleet.start()
    client.drop()
    while not fleet.finished:
        fleet.step()
        clock.advance(0.1)
    fleet.close()
    summary = fleet.summary()
    assert summary["published"] == 0 and summary["publish_errors"] >= 80
    assert summary["labels_written"] == 0
    with open(labels_file, encoding="utf-8") as file:
        assert file.read() == "run_id,device_id,ts,seq,kind,field,episode\n"


def test_overload_skips_instead_of_bursting():
    clock = FakeClock()
    broker = FakeBroker()
    fleet = Fleet(settings(devices=2, duration_s=60), broker.client("v"), clock=clock)
    fleet.start()
    clock.advance(30.0)
    fleet.step()
    fleet.close()
    summary = fleet.summary()
    assert summary["skipped_ticks"] >= 50
    assert summary["published"] <= 4


def test_settings_from_environment():
    values = {"PLACEMENT": "cloud", "EDGE_ID": "edge2", "MQTT_HOST": "fog", "DEVICES": "100", "SENSOR_INTERVAL_S": "1", "ANOMALY_RATE": "0.02", "RUN_ID": "r-1"}
    loaded = load_settings(values)
    assert loaded.placement == "cloud" and loaded.raw_prefix == "raw/agri/edge2" and loaded.devices == 100
    assert loaded.mqtt.client_id == "vsensors-edge2" and loaded.metrics_port == 9109
    assert loaded.time_scale == 60.0


def test_replay_defaults_to_real_time():
    loaded = load_settings({"PLACEMENT": "fog", "EDGE_ID": "e", "MQTT_HOST": "h", "VSENSORS_MODE": "replay"})
    assert loaded.time_scale == 1.0


@pytest.mark.parametrize(
    "changes",
    [
        {"SENSOR_INTERVAL_S": "0.5"},
        {"SENSOR_INTERVAL_S": "6"},
        {"ANOMALY_RATE": "1.5"},
        {"VSENSORS_MODE": "other"},
        {"RUN_ID": "a b"},
        {"RUN_ID": "a.b"},
        {"RUN_ID": "a,b"},
        {"SCAN_START": "yesterday"},
        {"PLACEMENT": ""},
        {"EDGE_ID": ""},
        {"MQTT_HOST": ""},
    ],
)
def test_bad_settings(changes):
    base = {"PLACEMENT": "fog", "EDGE_ID": "e", "MQTT_HOST": "h"}
    with pytest.raises(ConfigError):
        load_settings({**base, **changes})
