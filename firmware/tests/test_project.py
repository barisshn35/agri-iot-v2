import configparser
import re
from pathlib import Path

import pytest

from agri_common import schema

CORE = Path(__file__).resolve().parent.parent / "lib" / "agri_core" / "src"
ESP_ENVS = ("field-tls-off", "field-tls-on", "climate-tls-off", "climate-tls-on")
RUNTIME_ENVS = ("field", "climate")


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
    for env in RUNTIME_ENVS:
        assert ini[f"env:{env}"]["extends"] == "esp32_base"
        assert ini[f"env:{env}"]["custom_node_role"] == env
        assert ini[f"env:{env}"]["custom_mqtt_tls"] == "off"
        assert ini[f"env:{env}"]["custom_runtime_config"] == "on"
    for env in ESP_ENVS:
        assert ini[f"env:{env}"].get("custom_runtime_config", "off") == "off"
    assert [e.strip() for e in ini["platformio"]["default_envs"].split(",")] == list(RUNTIME_ENVS + ESP_ENVS)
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
    assert len(values) == 4
    assert all(value == "" for value in values)
    assert "#" not in example
    for name in ("WIFI_SSID", "WIFI_PASSWORD", "MQTT_PASSWORD", "MQTT_CA_PEM"):
        assert f'static const char {name}[] = "";' in example
    assert "secrets.h" in (repo / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_ssid_lives_only_in_the_secrets(main_source):
    config = (CORE / "node_config.h").read_text(encoding="utf-8")
    assert "WIFI_SSID" not in config
    assert '"agri-field"' not in config
    assert "WiFi.begin(secrets::WIFI_SSID, secrets::WIFI_PASSWORD);" in main_source
    assert r"secrets::WIFI_SSID[0] != '\0' && secrets::WIFI_PASSWORD[0] != '\0'" in main_source
    assert "if (!wifiSecretsPresent()) Serial.println(\"error: secrets are empty, the node stays offline\");" in main_source


def test_fallback_copies_the_example_when_secrets_are_missing(firmware):
    script = (firmware / "scripts" / "build_config.py").read_text(encoding="utf-8")
    assert '"secrets.h.example"' in script
    assert 'generated / "secrets.h"' in script
    assert "env.Prepend(CPPPATH" in script


def test_calibration_example_holds_starting_values_and_is_the_only_one_committed(firmware, repo):
    example = (firmware / "include" / "calibration.h.example").read_text(encoding="utf-8")
    values = dict(re.findall(r"static const \w+ (\w+) = ([^;]+);", example))
    assert values == {
        "SOIL10_DRY_RAW": "3200",
        "SOIL10_WET_RAW": "1400",
        "SOIL30_DRY_RAW": "3200",
        "SOIL30_WET_RAW": "1400",
        "PULSES_PER_LITRE": "5880.0",
        "RAIN_SENSOR": "false",
    }
    assert "#" not in example
    assert "calibration.h" in (repo / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_fallback_copies_the_calibration_example_when_it_is_missing(firmware):
    script = (firmware / "scripts" / "build_config.py").read_text(encoding="utf-8")
    assert '"calibration.h.example"' in script
    assert 'generated / "calibration.h"' in script
    assert "provide_calibration(project)" in script


def test_main_applies_calibration_and_prints_raw_values(main_source):
    for name in ("SOIL10_DRY_RAW", "SOIL10_WET_RAW", "SOIL30_DRY_RAW", "SOIL30_WET_RAW", "PULSES_PER_LITRE", "RAIN_SENSOR"):
        assert f"calibration::{name}" in main_source
    assert r'Serial.printf("raw soil10=%d soil30=%d\n"' in main_source
    assert "if (config.rainSensor)" in main_source


def test_build_script_defines_the_runtime_config_switch(firmware):
    script = (firmware / "scripts" / "build_config.py").read_text(encoding="utf-8")
    assert 'RUNTIME = ("off", "on")' in script
    assert 'env.GetProjectOption("custom_runtime_config", "off")' in script
    assert '("RUNTIME_CONFIG", 1 if runtime == "on" else 0)' in script


def test_main_reads_the_config_topic_and_falls_back_to_nvs(main_source):
    assert "configTopicFor(configTopic, sizeof(configTopic), core->deviceId());" in main_source
    assert "if (runtimeConfigEnabled()) mqtt.subscribe(configTopic, 1);" in main_source
    assert 'preferences.begin("agri-cfg", true)' in main_source
    assert "selectRuntimeConfig(json, length > 0 ? length - 1 : 0, buildMode, buildTls)" in main_source
    assert "compareRuntimeConfig(runtime, incoming, secrets::MQTT_CA_PEM[0] != '\\0')" in main_source
    assert "ESP.restart();" in main_source
    assert "core->setStimulus(runtime.stimulus);" in main_source
    assert main_source.index("saveRuntimeConfig(pendingConfig)") < main_source.index("ESP.restart();")


def test_ina219_is_tried_on_both_roles(main_source):
    assert main_source.count("ina219Ok = ina219.begin();") == 2
    assert "if (ina219Ok && nowMs - lastPowerMs" in main_source


def test_sensor_field_limits_match_the_schema_file():
    source = (CORE / "measure.cpp").read_text(encoding="utf-8")
    rows = re.findall(r'\{"(\w+)", (-?\d+), (\d+)\}', source)
    sensor = schema.load_schema("sensor")
    assert len(rows) == 8
    assert not {name for name, _, _ in rows} & set(sensor["required"])
    assert {name for name, _, _ in rows} == {entry["required"][0] for entry in sensor["anyOf"]}
    for name, minimum, maximum in rows:
        field = sensor["properties"][name]
        assert field["minimum"] == int(minimum)
        assert field["maximum"] == int(maximum)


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
