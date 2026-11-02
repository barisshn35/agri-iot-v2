import configparser
import re
from pathlib import Path

import pytest

from agri_common import schema

CORE = Path(__file__).resolve().parent.parent / "lib" / "agri_core" / "src"
ESP_ENVS = ("field-tls-off", "field-tls-on", "climate-tls-off", "climate-tls-on")


def config_value(name):
    match = re.search(rf"const \w+ {name}(?:\[\])? = ([^;]+);", (CORE / "node_config.h").read_text(encoding="utf-8"))
    assert match, name
    return match.group(1).strip().strip('"')


@pytest.fixture
def ini(firmware):
    parser = configparser.ConfigParser()
    parser.read(firmware / "platformio.ini", encoding="utf-8")
    return parser


@pytest.mark.parametrize(
    "name,expected",
    [
        ("PIN_SOIL_10CM", "34"),
        ("PIN_SOIL_30CM", "35"),
        ("PIN_DS18B20", "4"),
        ("PIN_FLOW", "27"),
        ("PIN_RELAY", "26"),
        ("PIN_I2C_SDA", "21"),
        ("PIN_I2C_SCL", "22"),
        ("PIN_RAIN_AO", "34"),
        ("PIN_RAIN_DO", "25"),
        ("I2C_INA219", "0x40"),
        ("I2C_BH1750", "0x23"),
        ("I2C_BME280_LOW", "0x76"),
        ("I2C_BME280_HIGH", "0x77"),
        ("HUB_HOST", "192.168.50.1"),
        ("WIFI_SSID", "agri-field"),
        ("RAW_PREFIX", "raw/agri"),
        ("MQTT_PORT_PLAIN", "1883"),
        ("MQTT_PORT_TLS", "8883"),
        ("HEARTBEAT_INTERVAL_MS", "10000"),
    ],
)
def test_pins_and_addresses_follow_the_field_system_document(name, expected):
    assert config_value(name) == expected


def test_documented_pins_appear_in_the_field_system_document(repo):
    text = (repo / "docs" / "field-system.md").read_text(encoding="utf-8")
    for pin in ("GPIO34", "GPIO35", "GPIO4", "GPIO27", "GPIO26", "GPIO21/22", "GPIO25"):
        assert pin in text
    for address in ("0x40", "0x76", "0x77", "0x23"):
        assert address in text


def test_adc_pins_are_on_adc1(firmware):
    for name in ("PIN_SOIL_10CM", "PIN_SOIL_30CM", "PIN_RAIN_AO"):
        assert 32 <= int(config_value(name)) <= 39


def test_platformio_has_native_and_four_pinned_esp32_environments(ini):
    assert ini.has_section("env:native")
    assert ini["platformio"]["test_dir"] == "native_tests"
    for env in ESP_ENVS:
        assert ini[f"env:{env}"]["extends"] == "esp32_base"
        role, _, tls = env.split("-")
        assert ini[f"env:{env}"]["custom_node_role"] == role
        assert ini[f"env:{env}"]["custom_mqtt_tls"] == tls
    assert [e.strip() for e in ini["platformio"]["default_envs"].split(",")] == list(ESP_ENVS)
    base = ini["esp32_base"]
    assert base["board"] == "esp32doit-devkit-v1"
    assert re.fullmatch(r"platformio/espressif32@\d+\.\d+\.\d+", base["platform"])
    assert re.fullmatch(r"platformio/native@\d+\.\d+\.\d+", ini["env:native"]["platform"])
    for section in (base["lib_deps"], ini["env:native"]["lib_deps"]):
        for line in filter(None, (item.strip() for item in section.splitlines())):
            assert re.search(r"@\d+\.\d+\.\d+$", line), line


def test_mode_is_validated_by_the_build_script(firmware):
    script = (firmware / "scripts" / "build_config.py").read_text(encoding="utf-8")
    assert 'MODES = ("edge", "fog", "cloud")' in script
    assert "AGRI_MODE" in script
    assert 'define_text("MODE", mode)' in script


def test_only_the_secrets_example_exists_and_it_is_empty(firmware, repo):
    example = (firmware / "include" / "secrets.h.example").read_text(encoding="utf-8")
    values = re.findall(r'\[\] = "([^"]*)";', example)
    assert len(values) == 3
    assert all(value == "" for value in values)
    assert "#" not in example
    for name in ("WIFI_PASSWORD", "MQTT_PASSWORD", "MQTT_CA_PEM"):
        assert name in example
    assert "secrets.h" in (repo / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_fallback_copies_the_example_when_secrets_are_missing(firmware):
    script = (firmware / "scripts" / "build_config.py").read_text(encoding="utf-8")
    assert '"secrets.h.example"' in script
    assert 'generated / "secrets.h"' in script
    assert "env.Prepend(CPPPATH" in script


def test_sensor_field_limits_match_the_schema_file():
    source = (CORE / "measure.cpp").read_text(encoding="utf-8")
    rows = re.findall(r'\{"(\w+)", (-?\d+), (\d+), (true|false)\}', source)
    sensor = schema.load_schema("sensor")
    assert len(rows) == 8
    required = {"soil_moisture", "temp_c", "humidity"}
    assert required <= set(sensor["required"])
    for name, minimum, maximum, is_required in rows:
        field = sensor["properties"][name]
        assert field["minimum"] == int(minimum)
        assert field["maximum"] == int(maximum)
        assert (name in sensor["required"]) == (is_required == "true")


def test_native_tests_read_the_shared_vectors_and_copy_no_values(firmware):
    source = (firmware / "native_tests" / "test_core" / "test_main.cpp").read_text(encoding="utf-8")
    assert "/testdata/rule_vectors.json" in source
    assert "/schemas/" in source
    assert "first_reading_above_open_threshold" not in source


def test_core_library_has_no_hardware_dependency():
    for path in CORE.iterdir():
        text = path.read_text(encoding="utf-8")
        assert "Arduino.h" not in text, path.name
        assert "esp_" not in text, path.name
