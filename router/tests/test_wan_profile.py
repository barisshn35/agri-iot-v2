from __future__ import annotations

import pytest

from conftest import ROUTER, Lab

NETEM = {
    "good": ["netem", "delay", "10ms", "2ms"],
    "rural": ["netem", "delay", "60ms", "15ms", "distribution", "normal", "loss", "1%", "rate", "2mbit"],
    "poor": ["netem", "delay", "150ms", "40ms", "distribution", "normal", "loss", "5%", "rate", "512kbit"],
}


def test_profiles_conf_has_the_exact_values():
    rows = [line.split() for line in (ROUTER / "profiles.conf").read_text(encoding="utf-8").splitlines()]
    assert rows == [
        ["good", "10ms", "2ms", "-", "-", "-"],
        ["rural", "60ms", "15ms", "normal", "1%", "2mbit"],
        ["poor", "150ms", "40ms", "normal", "5%", "512kbit"],
        ["alias", "bad", "poor"],
    ]


@pytest.mark.parametrize("name", ["good", "rural", "poor"])
def test_dry_run_prints_one_netem_qdisc_per_exit(lab: Lab, name):
    r = lab.run("wan-profile.sh", "--dry-run", name)
    assert r.rc == 0, r.err
    assert r.has("tc", "qdisc", "replace", "dev", lab.wan_a, "root", *NETEM[name])
    assert r.has("tc", "qdisc", "replace", "dev", lab.wan_b, "root", *NETEM[name])
    assert not lab.qdisc(lab.wan_a) and not lab.state.exists()
    assert not [e for e in lab.events() if e.startswith("tc ")]


@pytest.mark.parametrize("name", ["good", "rural", "poor"])
def test_profile_is_accepted_by_netem_grammar_and_saved(lab: Lab, name):
    r = lab.run("wan-profile.sh", name)
    assert r.rc == 0, r.err
    expected = "qdisc netem 8001: root " + " ".join(NETEM[name][1:])
    assert lab.qdisc(lab.wan_a) == expected
    assert lab.qdisc(lab.wan_b) == expected
    assert (lab.state / "profile").read_text().strip() == name
    assert not [e for e in lab.events() if " tbf " in e or " htb " in e or "parent" in e]


def test_interface_names_come_from_the_addresses(lab: Lab):
    lab.env.update(FAKE_WAN_A_IF="eth7", FAKE_WAN_B_IF="weird.42")
    r = lab.run("wan-profile.sh", "good")
    assert r.rc == 0, r.err
    assert lab.qdisc("eth7") and lab.qdisc("weird.42")
    assert not lab.qdisc("enp3s0")


def test_interfaces_can_be_set_in_the_config(lab: Lab):
    lab.set_conf(WAN_A_IF="left0", WAN_B_IF="right0")
    assert lab.run("wan-profile.sh", "good").rc == 0
    assert lab.qdisc("left0") and lab.qdisc("right0")


def test_no_interface_with_the_address_is_a_runtime_failure(lab: Lab):
    lab.set_conf(WAN_A_ADDR="10.99.0.1")
    r = lab.run("wan-profile.sh", "good")
    assert r.rc == 1 and "10.99.0.1" in r.err


def test_bad_is_an_alias_of_poor(lab: Lab):
    assert lab.run("wan-profile.sh", "bad").rc == 0
    assert (lab.state / "profile").read_text().strip() == "poor"
    assert lab.qdisc(lab.wan_b).endswith(" ".join(NETEM["poor"][1:]))


def test_clear_removes_netem_and_is_idempotent(lab: Lab):
    assert lab.run("wan-profile.sh", "rural").rc == 0
    assert lab.run("wan-profile.sh", "clear").rc == 0
    assert lab.qdisc(lab.wan_a) is None and lab.qdisc(lab.wan_b) is None
    assert (lab.state / "profile").read_text().strip() == "clear"
    assert lab.run("wan-profile.sh", "clear").rc == 0


def test_tc_failure_does_not_save_the_profile(lab: Lab):
    r = lab.run("wan-profile.sh", "good", env={"FAKE_TC_FAIL": "1"})
    assert r.rc == 1
    assert not (lab.state / "profile").exists()


@pytest.mark.parametrize("args", [
    [], ["moon"], ["good;reboot"], ["$(id)"], ["good", "rural"], ["--bogus", "good"], ["GOOD"], ["--config"],
])
def test_invalid_arguments(lab: Lab, args):
    r = lab.run("wan-profile.sh", *args)
    assert r.rc == 2, (r.out, r.err)
    assert not [e for e in lab.events() if e.startswith("tc ")]


def test_requires_root_without_dry_run(lab: Lab):
    (lab.bin / "id").write_text("#!/usr/bin/env bash\necho 1000\n", encoding="utf-8", newline="\n")
    r = lab.run("wan-profile.sh", "good")
    assert r.rc == 1 and "root" in r.err
    assert not lab.events()


def test_dry_run_without_addresses_uses_placeholders(lab: Lab):
    lab.set_conf(WAN_A_ADDR="10.99.0.1", WAN_B_ADDR="10.99.0.2")
    r = lab.run("wan-profile.sh", "--dry-run", "good")
    assert r.rc == 0 and r.has("tc", "qdisc", "replace", "dev", "wan-b", "root", *NETEM["good"])


@pytest.mark.parametrize("name", ["good", "rural", "poor", "bad", "clear"])
def test_dry_run_sets_no_queue_size_and_no_child_qdisc(lab: Lab, name):
    r = lab.run("wan-profile.sh", "--dry-run", name)
    assert r.rc == 0, r.err
    commands = [line for line in r.out.splitlines() if line.startswith("tc ")]
    assert [line for line in commands if " del " in line or " replace " in line], r.out
    for line in commands:
        for word in ("limit", "parent", "pfifo"):
            assert word not in line
