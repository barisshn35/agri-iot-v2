import json

import pytest
from conftest import CLOUD, CLOUD_ENV, FOG, sensor

from agri_common import schema


def test_fog_routes_every_edge_prefix_to_the_fog_broker(make_harness):
    h = make_harness()
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor())
    h.send("raw/agri/edge2/sensors/vs-edge2-0001", sensor(device="vs-edge2-0001", msg_id="m2"))
    assert {m.topic for m in h.fog.messages("agri/sensors/+")} == {"agri/sensors/vs-edge1-0001", "agri/sensors/vs-edge2-0001"}
    assert h.cloud.messages() == []


def test_edge_gateway_serves_only_its_own_prefix(make_harness):
    h = make_harness(PLACEMENT="edge", EDGE_ID="edge1")
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor(arch="edge"))
    h.send("raw/agri/edge2/sensors/vs-edge2-0001", sensor(device="vs-edge2-0001", arch="edge", msg_id="m2"))
    assert [m.topic for m in h.fog.messages("agri/sensors/+")] == ["agri/sensors/vs-edge1-0001"]
    assert h.cloud.messages() == []


def test_cloud_routes_to_the_cloud_broker_only(make_harness):
    h = make_harness(**CLOUD_ENV)
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor(arch="cloud"))
    assert [m.topic for m in h.cloud.messages("agri/sensors/+")] == ["agri/sensors/vs-edge1-0001"]
    assert h.fog.messages("agri/#") == []
    assert h.cloud.messages("raw/#") == []


@pytest.mark.parametrize("placement", ["edge", "fog"])
def test_upstream_settings_are_ignored_outside_cloud(make_harness, placement):
    h = make_harness(PLACEMENT=placement, EDGE_ID="edge1", UPSTREAM_MQTT_HOST=CLOUD)
    assert h.config.upstream is None and h.target is h.device
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor(arch=placement))
    assert h.cloud.messages() == []


def test_field_hub_uses_the_plain_raw_prefix(make_harness):
    h = make_harness(RAW_PREFIX="raw/agri")
    h.send("raw/agri/sensors/n1", sensor(device="n1", source="esp32"))
    assert len(h.fog.messages("agri/sensors/n1")) == 1
    h.fog.inject("agri/cmd/n1", {"action": "open", "ts": 1_760_000_000.0, "msg_id": "m1"})
    assert len(h.fog.messages("raw/agri/cmd/n1")) == 1


def test_payload_is_forwarded_unchanged_with_optional_fields(make_harness):
    h = make_harness()
    raw = json.dumps(sensor(soil_moisture_30=21.0, lux=100.0))
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", raw)
    assert h.fog.messages("agri/sensors/+")[0].payload == raw.encode()


@pytest.mark.parametrize(
    "device, fields",
    [
        ("n1", {"soil_moisture": 38.25, "soil_moisture_30": 41.0, "soil_temp_c": 21.5}),
        ("n2", {"temp_c": 18.4, "humidity": 62.5, "pressure_hpa": 1013.2, "lux": 12000.0, "rain": 5.5}),
        ("n1", {"soil_moisture": 38.25, "soil_moisture_30": 41.0, "sensor_faults": ["soil_temp_c"]}),
    ],
)
def test_field_readings_pass_through_without_added_fields(make_harness, device, fields):
    h = make_harness(RAW_PREFIX="raw/agri")
    message = {"device_id": device, "arch": "fog", "ts": 1_760_000_000.0, "source": "esp32", "msg_id": f"{device}.1.1.1", **fields}
    raw = json.dumps(message)
    h.send(f"raw/agri/sensors/{device}", raw)
    assert [m.payload for m in h.fog.messages(f"agri/sensors/{device}")] == [raw.encode()]


@pytest.mark.parametrize(
    "fields",
    [
        {"soil_moisture": 38.25, "sensor_faults": ["battery"]},
        {"soil_moisture": 38.25, "sensor_faults": ["soil_moisture"]},
        {"sensor_faults": ["soil_moisture"]},
    ],
)
def test_invalid_sensor_faults_are_rejected(make_harness, fields):
    h = make_harness(RAW_PREFIX="raw/agri")
    h.send("raw/agri/sensors/n1", {"device_id": "n1", "arch": "fog", "ts": 1_760_000_000.0, "source": "esp32", "msg_id": "m", **fields})
    assert h.fog.messages("agri/sensors/n1") == []


def test_reading_without_a_measurement_is_rejected(make_harness):
    h = make_harness(RAW_PREFIX="raw/agri")
    h.send("raw/agri/sensors/n1", {"device_id": "n1", "arch": "fog", "ts": 1_760_000_000.0, "source": "esp32", "msg_id": "m"})
    assert h.fog.messages("agri/sensors/n1") == []


@pytest.mark.parametrize(
    "segment, kind, key, message",
    [
        ("actuator", "actuator", "vs-edge1-0001", {"device_id": "vs-edge1-0001", "arch": "fog", "ts": 1_760_000_000.0, "action": "open", "reason": "threshold", "decision_ms": 1.0, "msg_id": "m"}),
        ("power", "power", "vs-edge1-0001", {"device_id": "vs-edge1-0001", "ts": 1_760_000_000.0, "arch": "fog", "tls": False, "current_ma": 1.0, "voltage_v": 5.0, "power_mw": 5.0, "msg_id": "m"}),
        ("status", "status", "n1", {"node": "n1", "ts": 1_760_000_000.0, "wan_state": "up", "queue_len": 0, "uptime_s": 1, "buffer_len": 0, "wifi_rssi": -50}),
    ],
)
def test_other_uplink_kinds_follow_the_same_path(make_harness, segment, kind, key, message):
    h = make_harness(**CLOUD_ENV)
    h.send(f"raw/agri/edge1/{segment}/{key}", message)
    assert [m.json() for m in h.cloud.messages(schema.topic_for(kind, key))] == [message]


def test_status_without_msg_id_is_not_deduplicated(make_harness):
    h = make_harness()
    status = {"node": "n1", "ts": 1_760_000_000.0, "wan_state": "up", "queue_len": 0}
    h.send("raw/agri/edge1/status/n1", status)
    h.send("raw/agri/edge1/status/n1", status)
    assert len(h.fog.messages("agri/status/n1")) == 2


def test_duplicate_reading_is_dropped_but_same_msg_id_on_actuator_is_not(make_harness):
    h = make_harness()
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor())
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor())
    h.send("raw/agri/edge1/actuator/vs-edge1-0001", {
        "device_id": "vs-edge1-0001", "arch": "fog", "ts": 1_760_000_000.0, "action": "open",
        "reason": "threshold", "decision_ms": 1.0, "msg_id": "m1",
    })
    assert len(h.fog.messages("agri/sensors/+")) == 1
    assert len(h.fog.messages("agri/actuator/+")) == 1
    assert h.metric("gw_deduplicated_messages_total", kind="sensor") == 1


@pytest.mark.parametrize(
    "topic, payload, kind, reason",
    [
        ("raw/agri/edge1/sensors/vs-edge1-0001", "{bad", "sensor", "bad_json"),
        ("raw/agri/edge1/sensors/vs-edge1-0001", "[]", "sensor", "not_object"),
        ("raw/agri/edge1/sensors/vs-edge1-0001", json.dumps({"device_id": "vs-edge1-0001"}), "sensor", "missing_field"),
        ("raw/agri/edge1/sensors/vs-edge1-0001", json.dumps(sensor(soil_moisture=200)), "sensor", "bad_field"),
        ("raw/agri/edge1/sensors/vs-edge1-0001", json.dumps(sensor(gw="x")), "sensor", "unknown_field"),
        ("raw/agri/edge1/sensors/other", json.dumps(sensor()), "sensor", "id_mismatch"),
        ("raw/agri/edge1/sensors/vs-edge1-0001", "x" * 5000, "sensor", "too_large"),
    ],
)
def test_invalid_messages_are_counted_and_not_routed(make_harness, topic, payload, kind, reason):
    h = make_harness()
    h.send(topic, payload)
    assert h.fog.messages("agri/#") == []
    assert h.metric("gw_invalid_messages_total", kind=kind, reason=reason) == 1


def test_missing_msg_id_is_rejected(make_harness):
    h = make_harness()
    message = sensor()
    del message["msg_id"]
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", message)
    assert h.metric("gw_invalid_messages_total", kind="sensor", reason="missing_field") == 1


def test_future_timestamp_rejected_old_timestamp_kept(make_harness):
    h = make_harness()
    h.clock.advance(1000)
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor(ts=h.clock() + 301, msg_id="future"))
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor(ts=h.clock() - 900, msg_id="old"))
    assert [m.json()["msg_id"] for m in h.fog.messages("agri/sensors/+")] == ["old"]
    assert h.metric("gw_invalid_messages_total", kind="sensor", reason="future_ts") == 1


def test_device_filter_on_uplink(make_harness):
    h = make_harness(DEVICE_FILTER="n1")
    h.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor())
    assert h.fog.messages("agri/#") == []
    assert h.metric("gw_filtered_messages_total", kind="sensor") == 1
