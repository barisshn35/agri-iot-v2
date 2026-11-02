import json
import logging
from pathlib import Path

import pytest

import agri_common
from agri_common import config, ids, timeutil
from agri_common.config import ConfigError, Env
from agri_common.dedup import DedupCache


def test_to_ts_is_floored_to_milliseconds_and_keeps_order():
    assert timeutil.to_ts(1_760_000_000.1239) == 1_760_000_000.123
    samples = [1_760_000_000.0 + i * 0.00037 for i in range(5000)]
    rounded = [timeutil.to_ts(s) for s in samples]
    assert rounded == sorted(rounded)
    assert all(r <= s for r, s in zip(rounded, samples))


def test_msg_ids():
    assert ids.new_msg_id() != ids.new_msg_id()
    assert ids.reading_msg_id("run1", "vs-edge1-0001", 7) == "run1.vs-edge1-0001.7"
    with pytest.raises(ValueError):
        ids.reading_msg_id("bad run", "n1", 0)


@pytest.mark.parametrize(
    "device, edge",
    [("vs-edge1-0001", "edge1"), ("vs-edge-1-12345", "edge-1"), ("n1", None), ("vs-edge1-abc", None), ("vs--0001", None)],
)
def test_edge_of_virtual_device(device, edge):
    assert ids.edge_of_virtual_device(device) == edge


def test_device_ids_are_padded():
    assert ids.virtual_device_id("edge2", 7) == "vs-edge2-0007"
    assert ids.virtual_device_id("edge2", 12345) == "vs-edge2-12345"


def test_device_filter_does_not_match_a_longer_edge_name():
    allowed = ids.DeviceFilter.parse("vs-edge1-*")
    assert allowed.allows("vs-edge1-0001")
    assert not allowed.allows("vs-edge10-0001")
    assert ids.DeviceFilter.parse("n1, n2").allows("n2")
    with pytest.raises(ValueError):
        ids.DeviceFilter.parse(" , ")


def test_dedup_cache_bound_and_forget():
    cache = DedupCache(2)
    assert not cache.seen("a")
    assert cache.seen("a")
    assert cache.duplicates == 1
    assert not cache.seen("b")
    assert not cache.seen("c")
    assert len(cache) == 2
    assert not cache.seen("a")
    cache.forget("a")
    assert not cache.seen("a")
    with pytest.raises(ValueError):
        DedupCache(0)


def test_env_parsers():
    env = Env({"A": " 5 ", "B": "x", "C": "1.5", "D": "ON", "E": "", "F": "Fog"})
    assert env.integer("A", 0, 0, 10) == 5
    assert env.number("C", 0.0, 0.0, 2.0) == 1.5
    assert env.flag("D", False) is True
    assert env.text("E", "fallback") == "fallback"
    assert env.choice("F", ("edge", "fog")) == "fog"
    for call in (
        lambda: env.integer("B", 0, 0, 10),
        lambda: env.integer("A", 0, 6, 10),
        lambda: env.number("B", 0.0, 0.0, 1.0),
        lambda: env.flag("B", True),
        lambda: env.choice("B", ("edge",)),
        lambda: env.required("MISSING"),
        lambda: env.choice("MISSING", ("edge",)),
    ):
        with pytest.raises(ConfigError):
            call()


def test_nan_is_not_a_number_in_range():
    with pytest.raises(ConfigError):
        Env({"X": "nan"}).number("X", 0.0, 0.0, 1.0)


def test_mqtt_settings_defaults_and_secret_not_in_repr():
    settings = config.load_mqtt(Env({"MQTT_HOST": "h", "MQTT_USER": "u", "MQTT_PASSWORD": "pw-value"}), "MQTT_", "id")
    assert (settings.host, settings.port, settings.tls, settings.clean_session) == ("h", 1883, False, False)
    assert settings.keepalive_s == 15
    assert "pw-value" not in repr(settings)


def test_upstream_defaults_to_tls_port():
    settings = config.load_mqtt(Env({"UPSTREAM_MQTT_HOST": "c"}), "UPSTREAM_MQTT_", "id", tls_default=True)
    assert settings.tls is True and settings.port == 8883


def test_mqtt_settings_errors():
    with pytest.raises(ConfigError):
        config.load_mqtt(Env({}), "MQTT_", "id")
    with pytest.raises(ConfigError):
        config.load_mqtt(Env({"MQTT_HOST": "h", "MQTT_USER": "u"}), "MQTT_", "id")


def test_placement_and_names():
    assert config.load_placement(Env({"PLACEMENT": "CLOUD"})) == "cloud"
    with pytest.raises(ConfigError):
        config.load_placement(Env({"PLACEMENT": "moon"}))
    with pytest.raises(ConfigError):
        config.load_placement(Env({}))
    with pytest.raises(ConfigError):
        config.load_edge_id(Env({"EDGE_ID": "a/b"}))
    with pytest.raises(ConfigError):
        config.load_edge_id(Env({}), required=True)
    with pytest.raises(ConfigError):
        config.load_node_id(Env({"NODE_ID": "a b"}), "x")


def test_device_filter_defaults_from_edge_id():
    assert config.load_device_filter(Env({}), "edge1").patterns == ("vs-edge1-*",)
    assert config.load_device_filter(Env({}), None).patterns == ("*",)
    assert config.load_device_filter(Env({"DEVICE_FILTER": "n1,n2"}), "edge1").patterns == ("n1", "n2")


def test_profile_alias():
    assert config.load_profile(Env({"NET_PROFILE": "bad"})) == "poor"
    assert config.load_profile(Env({"NET_PROFILE": "RURAL"})) == "rural"
    assert config.load_profile(Env({})) == "clear"


def test_setup_logging_rejects_unknown_level():
    with pytest.raises(ConfigError):
        config.setup_logging(Env({"LOG_LEVEL": "loud"}))
    config.setup_logging(Env({"LOG_LEVEL": "warning"}))
    assert logging.getLogger("paho").level == logging.WARNING


def test_rule_vectors_file_is_well_formed():
    path = Path(agri_common.__file__).parent / "testdata" / "rule_vectors.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["parameters"] == {
        "open_below": 30.0, "close_above": 45.0, "min_open_s": 60.0, "min_closed_s": 60.0, "initial_state": "closed",
    }
    names = [case["name"] for case in document["cases"]]
    assert len(names) == len(set(names)) >= 10
    for case in document["cases"]:
        times = [step["t"] for step in case["steps"]]
        assert times == sorted(times)
        assert all(step["expect"] in ("open", "close", None) for step in case["steps"])
