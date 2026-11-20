import json

import pytest

from agri_common import sync
from agri_common.config import ConfigError, Env
from agri_common.schema import InvalidMessage

START = 1_760_000_040.0


def reading(device="d1", msg_id="r1.d1.1", **fields):
    message = {"device_id": device, "arch": "fog", "ts": START, "source": "virtual", "msg_id": msg_id}
    message.update(fields or {"soil_moisture": 40.0})
    return message


def test_settings_default_off_and_only_active_in_edge_and_fog():
    assert sync.load_sync(Env({}), "fog") == sync.SyncSettings(False, 60, "fog")
    assert not sync.load_sync(Env({}), "fog").active
    assert sync.load_sync(Env({"UPSTREAM_SYNC": "on"}), "edge").active
    assert sync.load_sync(Env({"UPSTREAM_SYNC": "on"}), "fog").active
    assert not sync.load_sync(Env({"UPSTREAM_SYNC": "on"}), "cloud").active
    assert sync.load_sync(Env({"SYNC_SUMMARY_S": "30"}), "fog").summary_s == 30
    with pytest.raises(ConfigError):
        sync.load_sync(Env({"UPSTREAM_SYNC": "yes"}), "fog")
    with pytest.raises(ConfigError):
        sync.load_sync(Env({"SYNC_SUMMARY_S": "0"}), "fog")


def test_topics_use_their_own_prefix():
    assert sync.topic("event", "d1") == "sync/event/d1"
    assert sync.topic("summary", "d1") == "sync/summary/d1"
    assert sync.TOPIC_FILTERS == ("sync/event/+", "sync/summary/+")
    assert sync.split_topic("sync/summary/d1") == ("summary", "d1")
    for bad in ("agri/sensors/d1", "sync/raw/d1", "sync/event", "sync/event/d1/x"):
        with pytest.raises(InvalidMessage):
            sync.split_topic(bad)


def test_window_boundaries_follow_the_wall_clock():
    windows = sync.SummaryWindows("fog", "fog", 60)
    windows.add_reading(reading(soil_moisture=10.0), 1_760_000_040.0)
    windows.add_reading(reading(soil_moisture=20.0), 1_760_000_099.999)
    windows.add_reading(reading(soil_moisture=30.0), 1_760_000_100.0)
    assert windows.due(1_760_000_099.999) == []
    first = windows.due(1_760_000_100.0)
    assert len(first) == 1
    summary = first[0]
    assert summary["window_start"] == 1_760_000_040.0 and summary["window_end"] == 1_760_000_100.0
    assert summary["count"] == 2
    assert summary["fields"]["soil_moisture"] == {"count": 2, "min": 10.0, "mean": 15.0, "max": 20.0}
    assert windows.due(1_760_000_100.5) == []
    second = windows.due(1_760_000_160.0)
    assert [item["window_start"] for item in second] == [1_760_000_100.0]
    assert second[0]["fields"]["soil_moisture"]["mean"] == 30.0


def test_min_mean_max_per_numeric_field_and_missing_fields():
    windows = sync.SummaryWindows("edge1", "edge", 60)
    windows.add_reading(reading(soil_moisture=10.0, temp_c=20.0, humidity=50.0), START)
    windows.add_reading(reading(soil_moisture=30.0, temp_c=24.0, sensor_faults=["humidity"]), START + 1)
    windows.add_reading(reading(soil_moisture=20.0, lux=1000.0), START + 2)
    summary = windows.due(START + 60)[0]
    assert summary["fields"] == {
        "humidity": {"count": 1, "min": 50.0, "mean": 50.0, "max": 50.0},
        "lux": {"count": 1, "min": 1000.0, "mean": 1000.0, "max": 1000.0},
        "soil_moisture": {"count": 3, "min": 10.0, "mean": 20.0, "max": 30.0},
        "temp_c": {"count": 2, "min": 20.0, "mean": 22.0, "max": 24.0},
    }
    assert summary["arch"] == "edge" and summary["node"] == "edge1"


def test_device_without_readings_gets_no_summary():
    windows = sync.SummaryWindows("fog", "fog", 60)
    windows.add_reading(reading(device="d1"), START)
    windows.set_actuator("d2", "open", START)
    windows.add_anomaly("d2", START)
    windows.add_reading(reading(device="d2", msg_id="r1.d2.1"), START + 60)
    first = windows.due(START + 60)
    assert [item["device_id"] for item in first] == ["d1"]
    second = windows.due(START + 120)
    assert [item["device_id"] for item in second] == ["d2"]
    assert second[0]["anomalies"] == 0
    assert windows.due(START + 600) == []


def test_anomaly_count_and_last_actuator_state():
    windows = sync.SummaryWindows("fog", "fog", 60)
    windows.add_reading(reading(), START)
    windows.add_anomaly("d1", START + 1)
    windows.add_anomaly("d1", START + 2)
    windows.set_actuator("d1", "open", START + 3)
    windows.set_actuator("d1", "close", START + 5)
    windows.set_actuator("d1", "open", START + 4)
    summary = windows.due(START + 60)[0]
    assert summary["anomalies"] == 2
    assert summary["actuator_state"] == "closed"
    windows.add_reading(reading(device="d9"), START + 60)
    assert windows.due(START + 120)[0]["actuator_state"] is None


def test_summary_ids_are_unique_and_stable():
    one = sync.SummaryWindows("fog", "fog", 60)
    two = sync.SummaryWindows("fog", "fog", 60)
    for windows in (one, two):
        windows.add_reading(reading(device="d1"), START)
        windows.add_reading(reading(device="d2"), START)
        windows.add_reading(reading(device="d1"), START + 60)
    ids_one = [item["sync_id"] for item in one.due(START + 120)]
    ids_two = [item["sync_id"] for item in two.due(START + 120)]
    assert ids_one == ids_two
    assert len(set(ids_one)) == 3
    other_node = sync.summary_id("edge2", "d1", START)
    assert other_node not in ids_one


def test_event_ids_are_stable_unique_and_bounded():
    assert sync.event_id("result", "run.d1.5") == sync.event_id("result", "run.d1.5") == "result.run.d1.5"
    assert sync.event_id("anomaly", "run.d1.5") != sync.event_id("result", "run.d1.5")
    long_id = "a" * 128
    bounded = sync.event_id("result", long_id)
    assert bounded.startswith("h.") and len(bounded) <= 128
    assert bounded == sync.event_id("result", long_id) != sync.event_id("anomaly", long_id)


def test_events_keep_the_original_fields():
    result = {"msg_id": "r.d1.3", "arch": "edge", "profile": "rural", "devices": 10, "t_sensor": START, "t_decision": START + 0.1, "t_actuator": START + 0.3}
    event = sync.result_event("edge1", "edge", "d1", result, "open")
    assert event == {
        "kind": "event", "event": "result", "sync_id": "result.r.d1.3", "msg_id": "r.d1.3", "device_id": "d1", "arch": "edge",
        "node": "edge1", "action": "open", "profile": "rural", "devices": 10,
        "t_sensor": START, "t_decision": START + 0.1, "t_actuator": START + 0.3,
    }
    anomaly = {"device_id": "d1", "arch": "fog", "ts": START + 1, "score": -0.4, "is_anomaly": True, "msg_id": "r.d1.4"}
    event = sync.anomaly_event("fog", anomaly, START)
    assert event["sync_id"] == "anomaly.r.d1.4" and event["msg_id"] == "r.d1.4"
    assert event["score"] == -0.4 and event["is_anomaly"] is True and event["t_sensor"] == START and event["ts"] == START + 1


def test_parse_checks_id_kind_and_device():
    message = {"kind": "summary", "sync_id": "summary.fog.d1.1", "device_id": "d1"}
    payload = sync.encode(message)
    assert sync.parse("summary", "d1", payload) == message
    assert json.loads(payload) == message
    for kind, device, body, reason in (
        ("event", "d1", payload, "id_mismatch"),
        ("summary", "d2", payload, "id_mismatch"),
        ("summary", "d1", b"{", "bad_json"),
        ("summary", "d1", b"[]", "not_object"),
        ("summary", "d1", sync.encode({"kind": "summary", "device_id": "d1"}), "missing_field"),
        ("summary", "d1", b"x" * (sync.MAX_PAYLOAD_BYTES + 1), "too_large"),
    ):
        with pytest.raises(InvalidMessage) as error:
            sync.parse(kind, device, body)
        assert error.value.reason == reason


def test_forwarder_client_id():
    assert sync.forwarder_client_id("fog") == "gateway-fog-sync"
    assert sync.forwarder_client_id("edge1") == "gateway-edge1-sync"

