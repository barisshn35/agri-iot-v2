import math

import pytest

from mqttmodel import BASE, BOOL_DIRECTIVES, KNOWN_DIRECTIVES, listeners, one, parse_conf, values

TIERS = ("fog", "cloud", "hub")
DEVICES = 1000
RATE_HZ = 1
OUTAGE_S = 600
SAFETY = 1.1
PAYLOAD_BOUND_BYTES = 512


def conf(tier):
    return parse_conf((BASE / tier / "mosquitto.conf").read_text(encoding="utf-8"))


@pytest.mark.parametrize("tier", TIERS)
def test_only_known_directives(tier):
    for line in conf(tier):
        assert line.key in KNOWN_DIRECTIVES, line
        if line.key in BOOL_DIRECTIVES:
            assert line.value in ("true", "false"), line


@pytest.mark.parametrize("tier", ("fog", "cloud"))
def test_authentication_required(tier):
    lines = conf(tier)
    assert one(lines, "allow_anonymous") == "false"
    assert one(lines, "per_listener_settings") == "false"
    assert one(lines, "password_file") == "/mosquitto/config/secrets/passwd"
    assert one(lines, "acl_file") == "/mosquitto/config/secrets/acl"


@pytest.mark.parametrize("tier", TIERS)
def test_no_bridge(tier):
    keys = {line.key for line in conf(tier)}
    assert not keys & {"connection", "address", "addresses", "topic", "remote_username", "bridge_cafile"}


@pytest.mark.parametrize("tier", TIERS)
def test_persistent_sessions_survive_a_restart(tier):
    lines = conf(tier)
    assert one(lines, "persistence") == "true"
    assert one(lines, "persistence_location") == "/mosquitto/data/"
    assert one(lines, "persistent_client_expiration") == "7d"
    assert one(lines, "queue_qos0_messages") == "false"


@pytest.mark.parametrize("tier", TIERS)
def test_queue_covers_ten_minute_outage_at_full_fleet(tier):
    lines = conf(tier)
    wanted = math.ceil(DEVICES * RATE_HZ * OUTAGE_S * SAFETY)
    assert int(one(lines, "max_queued_messages")) == wanted == 660000
    assert int(one(lines, "max_queued_bytes")) >= wanted * PAYLOAD_BOUND_BYTES


def test_readme_states_the_sizing_formula():
    text = (BASE / "README.md").read_text(encoding="utf-8")
    assert "D x R x T x S" in text
    assert "1000 x 1 x 600 x 1.1 = 660000" in text
    assert "660000 x 512 = 337920000" in text


def test_real_reading_fits_the_payload_bound():
    reading = (
        '{"device_id":"vs-edge100-0999","arch":"cloud","ts":1790000000.123,"soil_moisture":41.25,'
        '"temp_c":23.75,"humidity":61.5,"source":"virtual","msg_id":"run-0001.vs-edge100-0999.1234567"}'
    )
    assert len(reading) < PAYLOAD_BOUND_BYTES


def test_fog_listeners_are_container_ports_without_bind_addresses():
    found = listeners(conf("fog"))
    assert set(found) == {"1883", "1884"}
    assert all(not settings.get("certfile") for settings in found.values())


def test_monitor_listener_port_is_documented():
    text = (BASE / "README.md").read_text(encoding="utf-8")
    assert "`1884`" in text


def test_cloud_is_tls_only_with_a_connection_limit():
    found = listeners(conf("cloud"))
    assert set(found) == {"8883"}
    settings = found["8883"]
    assert settings["tls_version"] == "tlsv1.2"
    assert settings["cafile"].endswith("certs/ca.crt")
    assert settings["certfile"].endswith("certs/server.crt")
    assert settings["keyfile"].endswith("certs/server.key")
    assert settings["require_certificate"] == "false"
    assert int(settings["max_connections"]) == 32


def test_connection_limit_sits_under_each_listener():
    for tier in TIERS:
        for port, settings in listeners(conf(tier)).items():
            assert int(settings["max_connections"]) > 0, (tier, port)


def test_hub_offers_plain_and_tls():
    found = listeners(conf("hub"))
    assert set(found) == {"1883", "1884", "8883"}
    assert "certfile" not in found["1883"]
    assert "certfile" not in found["1884"]
    assert found["8883"]["certfile"].endswith("server.crt")


def test_hub_settings_are_per_listener_and_the_monitor_listener_has_its_own_files():
    lines = conf("hub")
    assert lines[0].key == "per_listener_settings" and lines[0].value == "true"
    blocks = {}
    current = None
    for line in lines:
        if line.key == "listener":
            current = blocks.setdefault(line.value, {})
        elif line.key in ("allow_anonymous", "password_file", "acl_file") and current is not None:
            current[line.key] = line.value
    assert not [line for line in lines[: [line.key for line in lines].index("listener")] if line.key in ("allow_anonymous", "password_file", "acl_file")]
    for port in ("1883", "8883"):
        assert blocks[port] == {
            "allow_anonymous": "false",
            "password_file": "/mosquitto/config/secrets/passwd",
            "acl_file": "/mosquitto/config/secrets/acl",
        }
    assert blocks["1884"] == {
        "allow_anonymous": "false",
        "password_file": "/mosquitto/config/secrets/passwd-monitor",
        "acl_file": "/mosquitto/config/secrets/acl-monitor",
    }


def test_autosave_does_not_block_every_thirty_seconds():
    for tier in TIERS:
        assert int(values(conf(tier), "autosave_interval")[0]) >= 300
