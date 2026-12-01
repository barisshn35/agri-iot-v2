import json

import pytest

from agri_common import schema
from agri_common.schema import InvalidMessage

TS = 1_760_000_000.123


def sensor(**changes):
    message = {
        "device_id": "vs-edge1-0001", "arch": "fog", "ts": TS, "soil_moisture": 31.5, "temp_c": 21.0,
        "humidity": 60.0, "source": "virtual", "msg_id": "r1.vs-edge1-0001.0",
    }
    message.update(changes)
    return message


VALID = {
    "sensor": sensor(soil_moisture_30=20.0, soil_temp_c=15.0, pressure_hpa=1000.0, lux=10.0, rain=1.0),
    "actuator": {"device_id": "n1", "arch": "edge", "ts": TS, "action": "open", "reason": "threshold", "decision_ms": 1.5, "msg_id": "m"},
    "anomaly": {"device_id": "n1", "arch": "cloud", "ts": TS, "score": -0.1, "is_anomaly": True, "msg_id": "m"},
    "power": {"device_id": "n1", "ts": TS, "arch": "edge", "tls": True, "current_ma": 80.0, "voltage_v": 5.0, "power_mw": 400.0, "msg_id": "m"},
    "status": {"node": "n1", "ts": TS, "wan_state": "up", "queue_len": 0, "uptime_s": 5, "buffer_len": 0, "wifi_rssi": -60},
    "results": {"msg_id": "m", "arch": "fog", "profile": "rural", "devices": 10, "t_sensor": TS, "t_decision": TS, "t_actuator": TS},
    "cmd": {"action": "close", "ts": TS, "msg_id": "m"},
}

CONTRACT_REQUIRED = {
    "sensor": {"device_id", "arch", "ts", "source", "msg_id"},
    "actuator": {"device_id", "arch", "ts", "action", "reason", "decision_ms", "msg_id"},
    "anomaly": {"device_id", "arch", "ts", "score", "is_anomaly", "msg_id"},
    "power": {"device_id", "ts", "arch", "tls", "current_ma", "voltage_v", "power_mw", "msg_id"},
    "status": {"node", "ts", "wan_state", "queue_len"},
    "results": {"msg_id", "arch", "profile", "devices", "t_sensor", "t_decision", "t_actuator"},
    "cmd": {"action", "ts", "msg_id"},
}


@pytest.mark.parametrize("kind", schema.KINDS)
def test_every_kind_has_a_valid_example(kind):
    assert schema.parse(kind, json.dumps(VALID[kind])) == VALID[kind]


@pytest.mark.parametrize("kind", schema.KINDS)
def test_required_fields_match_the_contract(kind):
    assert set(schema.load_schema(kind)["required"]) == CONTRACT_REQUIRED[kind]
    for name in CONTRACT_REQUIRED[kind]:
        message = dict(VALID[kind])
        del message[name]
        with pytest.raises(InvalidMessage) as err:
            schema.validate(kind, message)
        assert err.value.reason == "missing_field"


MEASUREMENTS = ("soil_moisture", "temp_c", "humidity", "soil_moisture_30", "soil_temp_c", "pressure_hpa", "lux", "rain")


def bare_sensor(**fields):
    return {"device_id": "n1", "arch": "fog", "ts": TS, "source": "esp32", "msg_id": "n1.1.1.1", **fields}


@pytest.mark.parametrize(
    "fields",
    [
        {"soil_moisture": 31.5, "soil_moisture_30": 33.0, "soil_temp_c": 18.0},
        {"temp_c": 21.0, "humidity": 60.0, "pressure_hpa": 1000.0, "lux": 10.0, "rain": 1.0},
    ],
)
def test_device_shaped_readings_are_valid(fields):
    assert schema.validate("sensor", bare_sensor(**fields)) == bare_sensor(**fields)


@pytest.mark.parametrize("name", ["soil_moisture", "temp_c", "humidity"])
def test_each_of_the_three_may_be_absent(name):
    message = sensor()
    del message[name]
    assert schema.validate("sensor", message) == message


@pytest.mark.parametrize("name", MEASUREMENTS)
def test_any_single_measurement_is_enough(name):
    message = bare_sensor(**{name: 500.0 if name == "pressure_hpa" else 10.0})
    assert schema.validate("sensor", message) == message


def test_reading_without_a_measurement_is_rejected():
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", bare_sensor())
    assert err.value.reason == "missing_field"


def test_sensor_faults_names_failed_fields():
    message = bare_sensor(soil_moisture=30.0, sensor_faults=["soil_temp_c", "soil_moisture_30"])
    assert schema.validate("sensor", message) == message


@pytest.mark.parametrize("name", MEASUREMENTS)
def test_every_measurement_may_be_named_in_sensor_faults(name):
    other = "rain" if name == "lux" else "lux"
    message = bare_sensor(**{other: 10.0}, sensor_faults=[name])
    assert schema.validate("sensor", message) == message


@pytest.mark.parametrize("faults", [["battery"], ["device_id"], [], ["lux", "lux"], "lux", [1], None])
def test_bad_sensor_faults_are_rejected(faults):
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", bare_sensor(soil_moisture=30.0, sensor_faults=faults))
    assert err.value.reason == "bad_field"


@pytest.mark.parametrize("name", MEASUREMENTS)
def test_field_in_sensor_faults_must_not_carry_a_value(name):
    value = 500.0 if name == "pressure_hpa" else 10.0
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", bare_sensor(**{name: value}, sensor_faults=[name]))
    assert err.value.reason == "bad_field"


def test_sensor_faults_is_not_a_measurement():
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", bare_sensor(sensor_faults=["soil_moisture"]))
    assert err.value.reason == "missing_field"


def test_every_measurement_has_a_value_rule_and_a_fault_name():
    sensor_schema = schema.load_schema("sensor")
    assert set(sensor_schema["properties"]["sensor_faults"]["items"]["enum"]) == set(MEASUREMENTS)
    assert {entry["then"]["not"]["required"][0] for entry in sensor_schema["allOf"]} == set(MEASUREMENTS)


def test_every_measurement_counts_for_the_any_of_rule():
    sensor_schema = schema.load_schema("sensor")
    assert {entry["required"][0] for entry in sensor_schema["anyOf"]} == set(MEASUREMENTS)
    assert set(MEASUREMENTS) <= set(sensor_schema["properties"])


@pytest.mark.parametrize("name", ["soil_moisture", "temp_c", "humidity"])
def test_null_is_not_a_missing_value(name):
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", sensor(**{name: None}))
    assert err.value.reason == "bad_field"


def test_status_event_fields():
    message = {"node": "nodewatch", "ts": TS, "wan_state": "up", "queue_len": 0, "event": "node_lost", "target": "n2"}
    assert schema.validate("status", message) == message
    with pytest.raises(InvalidMessage):
        schema.validate("status", {**message, "event": "other"})


@pytest.mark.parametrize("mode", ["none", "min_modem", "max_modem"])
def test_status_accepts_the_wifi_power_save_modes(mode):
    message = {**VALID["status"], "wifi_ps": mode}
    assert schema.validate("status", message) == message


@pytest.mark.parametrize("mode", ["unknown", "", "NONE", 0, None])
def test_status_refuses_other_wifi_power_save_values(mode):
    with pytest.raises(InvalidMessage) as err:
        schema.validate("status", {**VALID["status"], "wifi_ps": mode})
    assert err.value.reason == "bad_field"


@pytest.mark.parametrize(
    "changes",
    [
        {"soil_moisture": 101},
        {"soil_moisture": -1},
        {"temp_c": 100.5},
        {"soil_moisture": True},
        {"soil_moisture": "31"},
        {"arch": "mars"},
        {"source": "lora"},
        {"ts": 12.0},
        {"ts": 1e11},
        {"device_id": "a/b"},
        {"device_id": "+"},
        {"msg_id": ""},
        {"msg_id": "a b"},
    ],
)
def test_bad_values_rejected(changes):
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", sensor(**changes))
    assert err.value.reason == "bad_field"


def test_unknown_field_rejected():
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", sensor(stale=True))
    assert err.value.reason == "unknown_field"
    with pytest.raises(InvalidMessage) as err:
        schema.validate("sensor", bare_sensor(soil_moisture=30.0, stale=True))
    assert err.value.reason == "unknown_field"


@pytest.mark.parametrize("text", ['{"a":NaN}', '{"a":Infinity}', '{"a":-Infinity}', "{", "\xff"])
def test_bad_json(text):
    with pytest.raises(InvalidMessage) as err:
        schema.decode(text.encode("latin-1"))
    assert err.value.reason == "bad_json"


def test_overflowing_number_cannot_pass():
    with pytest.raises(InvalidMessage):
        schema.parse("sensor", json.dumps(sensor()).replace("31.5", "1e999"))


def test_not_object_and_too_large():
    with pytest.raises(InvalidMessage) as err:
        schema.decode(b"[1]")
    assert err.value.reason == "not_object"
    with pytest.raises(InvalidMessage) as err:
        schema.decode(b"{}" * 10, max_bytes=5)
    assert err.value.reason == "too_large"


def test_encode_validates_and_is_compact():
    assert schema.encode("cmd", VALID["cmd"]) == json.dumps(VALID["cmd"], separators=(",", ":")).encode()
    with pytest.raises(InvalidMessage):
        schema.encode("cmd", {"action": "open"})


@pytest.mark.parametrize(
    "topic, prefix, expected",
    [
        ("agri/sensors/n1", "agri", ("sensor", "n1")),
        ("raw/agri/edge1/actuator/vs-edge1-0001", "raw/agri/edge1", ("actuator", "vs-edge1-0001")),
        ("raw/agri/status/n2", "raw/agri", ("status", "n2")),
    ],
)
def test_split_topic(topic, prefix, expected):
    assert schema.split_topic(topic, prefix) == expected


@pytest.mark.parametrize(
    "topic, prefix",
    [
        ("agri/sensors", "agri"),
        ("agri/sensors/a/b", "agri"),
        ("agri/other/a", "agri"),
        ("other/sensors/a", "agri"),
        ("agri/sensors/a\n", "agri"),
    ],
)
def test_split_topic_rejects(topic, prefix):
    with pytest.raises(InvalidMessage) as err:
        schema.split_topic(topic, prefix)
    assert err.value.reason == "bad_topic"


def test_topic_for():
    assert schema.topic_for("sensor", "n1") == "agri/sensors/n1"
    assert schema.topic_for("cmd", "n1", "raw/agri/edge1") == "raw/agri/edge1/cmd/n1"
