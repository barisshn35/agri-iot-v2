import json
from pathlib import Path

import pytest

from agri_common import schema

PAYLOADS = Path(__file__).resolve().parent / "payloads"
KINDS = {
    "sensor_field": "sensor",
    "sensor_field_fault": "sensor",
    "sensor_climate": "sensor",
    "sensor_climate_rain": "sensor",
    "sensor_field_stimulus": "sensor",
    "actuator_open": "actuator",
    "actuator_safety_close": "actuator",
    "power": "power",
    "status": "status",
    "status_node": "status",
    "status_node_ps": "status",
    "command": "cmd",
}


def test_every_payload_file_is_covered():
    assert {path.stem for path in PAYLOADS.glob("*.json")} == set(KINDS)


@pytest.mark.parametrize("name,kind", KINDS.items())
def test_payload_validates_against_the_schema_file(name, kind):
    payload = (PAYLOADS / f"{name}.json").read_bytes()
    schema.parse(kind, payload)


@pytest.mark.parametrize("name,kind", [(n, k) for n, k in KINDS.items() if k != "cmd"])
def test_payload_routes_through_the_gateway_rules(name, kind):
    message = schema.parse(kind, (PAYLOADS / f"{name}.json").read_bytes())
    key = schema.message_key(kind, message)
    assert key in ("n1", "n2")
    assert schema.split_topic(schema.topic_for(kind, key, "raw/agri"), "raw/agri") == (kind, key)


@pytest.mark.parametrize("name,kind", [(n, k) for n, k in KINDS.items() if "ts" in json.loads((PAYLOADS / f"{n}.json").read_text())])
def test_timestamp_has_millisecond_resolution(name, kind):
    message = json.loads((PAYLOADS / f"{name}.json").read_text())
    assert round(message["ts"] * 1000) / 1000 == message["ts"]


def test_device_reason_is_the_contract_value():
    message = json.loads((PAYLOADS / "actuator_open.json").read_text())
    assert message["reason"] == "threshold"
    assert len(message["reason"]) <= 64


def test_field_payload_has_no_air_values():
    message = json.loads((PAYLOADS / "sensor_field.json").read_text())
    assert not {"temp_c", "humidity"} & set(message)
    assert {"soil_moisture", "soil_moisture_30", "soil_temp_c"} <= set(message)


def test_failed_field_is_named_and_has_no_value():
    message = json.loads((PAYLOADS / "sensor_field_fault.json").read_text())
    assert message["sensor_faults"] == ["soil_temp_c"]
    assert "soil_temp_c" not in message
    assert {"soil_moisture", "soil_moisture_30"} <= set(message)


def test_climate_payload_has_no_soil_values():
    message = json.loads((PAYLOADS / "sensor_climate.json").read_text())
    assert not {"soil_moisture", "soil_moisture_30", "soil_temp_c"} & set(message)
    assert {"temp_c", "humidity", "pressure_hpa", "lux"} <= set(message)
    assert "rain" not in message
    assert "sensor_faults" not in message


def test_climate_payload_with_a_rain_sensor_carries_rain():
    message = json.loads((PAYLOADS / "sensor_climate_rain.json").read_text())
    assert message["rain"] == 5.5


def test_firmware_holds_no_placeholder_values(firmware):
    for path in [*(firmware / "lib" / "agri_core" / "src").iterdir(), firmware / "src" / "main.cpp"]:
        assert "PLACEHOLDER" not in path.read_text(encoding="utf-8"), path.name
