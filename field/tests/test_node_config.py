import hashlib
import json
import re

import pytest

from conftest import REPO, needs_bash

pytestmark = needs_bash

STIMULUS = "1790000000:140:70:20:60"


def published(lab):
    return [event for event in lab.events() if event.startswith("mosquitto_pub")]


def output_cfg(result):
    return re.search(r"^device=(n[12]) cfg=([0-9a-f]{12})$", result.out, re.M).groups()


def output_payload(result):
    return json.loads(re.search(r"^payload=(.*)$", result.out, re.M).group(1))


def test_publishes_a_retained_configuration_as_the_hub_user(lab):
    result = lab.run("node-config.sh", "n1", "--arch", "fog", "--tls", "on", "--stimulus", STIMULUS, "--run-id", "f1-fog-tls1-k00")
    assert result.rc == 0, result.err
    device, cfg = output_cfg(result)
    payload = output_payload(result)
    assert device == "n1"
    assert payload == {
        "cfg": cfg,
        "arch": "fog",
        "tls": True,
        "stimulus": {"on": True, "epoch": 1790000000, "period_s": 140, "dry_s": 70, "dry_pct": 20, "wet_pct": 60},
    }
    body = '"arch":"fog","tls":true,"stimulus":{"on":true,"epoch":1790000000,"period_s":140,"dry_s":70,"dry_pct":20,"wet_pct":60}'
    assert cfg == hashlib.sha256(f"n1|f1-fog-tls1-k00|{body}".encode()).hexdigest()[:12]
    [event] = published(lab)
    assert " -h 127.0.0.1 -p 1883 -q 1 -u hub " in event
    assert " -t field/config/n1 -r -m " in event
    assert "do-not-show-this" not in event
    assert (lab.tmp / "pub-config.txt").read_text(encoding="utf-8") == "-P do-not-show-this\n"
    assert "do-not-show-this" not in result.out + result.err


def test_cfg_changes_with_the_run_and_with_every_setting(lab):
    base = ("n1", "--arch", "edge", "--tls", "off", "--stimulus", STIMULUS, "--run-id", "a")
    first = output_cfg(lab.run("node-config.sh", *base))[1]
    assert output_cfg(lab.run("node-config.sh", *base))[1] == first
    variants = [
        ("n2", *base[1:]),
        ("n1", "--arch", "fog", *base[3:]),
        (*base[:4], "on", *base[5:]),
        (*base[:6], "1790000001:140:70:20:60", *base[7:]),
        (*base[:8], "b"),
    ]
    seen = {first}
    for variant in variants:
        cfg = output_cfg(lab.run("node-config.sh", *variant))[1]
        assert cfg not in seen, variant
        seen.add(cfg)


def test_without_stimulus_the_wave_is_off(lab):
    result = lab.run("node-config.sh", "n2", "--arch", "cloud", "--tls", "off")
    assert result.rc == 0, result.err
    assert output_payload(result)["stimulus"] == {"on": False}
    assert " -t field/config/n2 " in published(lab)[0]


def test_clear_removes_the_retained_message(lab):
    result = lab.run("node-config.sh", "n1", "--clear")
    assert result.rc == 0, result.err
    assert "device=n1 cleared" in result.out
    [event] = published(lab)
    assert event.endswith("-t field/config/n1 -r -n")


def test_dry_run_publishes_nothing(lab):
    result = lab.run("node-config.sh", "n1", "--arch", "fog", "--tls", "off", "--dry-run")
    assert result.rc == 0, result.err
    assert "[dry-run] mosquitto_pub" in result.out
    assert published(lab) == []
    assert re.search(r"^device=n1 cfg=[0-9a-f]{12}$", result.out, re.M)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["n3", "--arch", "fog", "--tls", "off"],
        ["n1", "--arch", "hub", "--tls", "off"],
        ["n1", "--arch", "fog"],
        ["n1", "--arch", "fog", "--tls", "yes"],
        ["n1", "--arch", "fog", "--tls", "off", "--stimulus", "1790000000:140:70:20"],
        ["n1", "--arch", "fog", "--tls", "off", "--stimulus", "1790000000:140:140:20:60"],
        ["n1", "--arch", "fog", "--tls", "off", "--stimulus", "1790000000:10:5:20:60"],
        ["n1", "--arch", "fog", "--tls", "off", "--stimulus", "1790000000:140:70:60:20"],
        ["n1", "--arch", "fog", "--tls", "off", "--stimulus", "12:140:70:20:60"],
        ["n1", "--arch", "fog", "--tls", "off", "--run-id", "bad id"],
        ["n1", "--clear", "--arch", "fog"],
        ["n1", "--arch", "fog", "--tls", "off", "--bogus"],
    ],
)
def test_argument_validation(lab, args):
    result = lab.run("node-config.sh", *args)
    assert result.rc == 2, (args, result.out)
    assert published(lab) == []


def test_missing_password_or_failed_publish_is_an_error(lab):
    lab.hub_env.write_text("UPSTREAM_MQTT_HOST=203.0.113.10\n", encoding="utf-8", newline="\n")
    result = lab.run("node-config.sh", "n1", "--arch", "fog", "--tls", "off")
    assert result.rc == 1
    assert "FIELD_STATUS_MQTT_PASSWORD" in result.err
    lab.hub_env.write_text("FIELD_STATUS_MQTT_PASSWORD=do-not-show-this\n", encoding="utf-8", newline="\n")
    result = lab.run("node-config.sh", "n1", "--arch", "fog", "--tls", "off", env={"FAKE_PUB_FAIL": "1"})
    assert result.rc == 1
    assert "field/config/n1 not published" in result.err
    assert "cfg=" not in result.out


def listener_blocks(text):
    blocks = {}
    current = None
    for line in text.splitlines():
        if line.startswith("listener "):
            current = line.split()[1]
            blocks[current] = []
        elif current:
            blocks[current].append(line)
    return blocks


def test_both_field_listeners_stay_open_whatever_the_tls_setting(lab):
    blocks = listener_blocks((REPO / "broker" / "hub" / "mosquitto.conf").read_text(encoding="utf-8"))
    for port in ("1883", "8883"):
        assert "password_file /mosquitto/config/secrets/passwd" in blocks[port]
        assert "acl_file /mosquitto/config/secrets/acl" in blocks[port]
    compose = (REPO / "infra" / "compose" / "hub" / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"${FIELD_IP:-192.168.50.1}:1883:1883"' in compose
    assert '"${FIELD_IP:-192.168.50.1}:8883:8883"' in compose
    firewall = (REPO / "infra" / "firewall-role.sh").read_text(encoding="utf-8")
    assert 'allow "$HUB_FIELD_CIDR" 1883 tcp' in firewall
    assert 'allow "$HUB_FIELD_CIDR" 8883 tcp' in firewall
    outputs = {}
    for tls in ("on", "off"):
        result = lab.run("switch-mode.sh", "fog", "--tls", tls, "--dry-run")
        assert result.rc == 0, result.err
        outputs[tls] = [line for line in result.out.splitlines() if "pio run" not in line]
    assert outputs["on"] == outputs["off"]
