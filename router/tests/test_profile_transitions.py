from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import Lab

FRESH = {
    "good": {"delay": "10ms", "jitter": "2ms", "distribution": None, "loss": None, "rate": None, "limit": 1000},
    "rural": {"delay": "60ms", "jitter": "15ms", "distribution": "normal", "loss": "1%", "rate": "2mbit", "limit": 1000},
    "poor": {"delay": "150ms", "jitter": "40ms", "distribution": "normal", "loss": "5%", "rate": "512kbit", "limit": 1000},
}
DIST = {"good": "-", "rural": "normal", "poor": "normal"}


def without_handle(state):
    return {key: value for key, value in state.items() if key != "handle"}


def assert_exactly(lab: Lab, iface: str, profile: str) -> None:
    state = lab.netem(iface)
    assert state is not None
    assert without_handle(state) == FRESH[profile]
    assert lab.record(iface) == f"{state['handle']} {profile} {DIST[profile]}"


def test_replace_keeps_rate_and_distribution_of_the_previous_profile(lab: Lab):
    lab.shell(f"tc qdisc replace dev {lab.wan_a} root netem delay 150ms 40ms distribution normal loss 5% rate 512kbit")
    lab.shell(f"tc qdisc replace dev {lab.wan_a} root netem delay 10ms 2ms")
    state = without_handle(lab.netem(lab.wan_a))
    assert state["rate"] == "512kbit" and state["distribution"] == "normal"
    assert state["loss"] is None and state["delay"] == "10ms"


@pytest.mark.parametrize("before,after", [("poor", "good"), ("poor", "rural"), ("rural", "good"), ("good", "poor"), ("rural", "rural")])
def test_profile_change_leaves_nothing_of_the_previous_profile(lab: Lab, before, after):
    assert lab.run("wan-profile.sh", before).rc == 0
    handles = {iface: lab.netem(iface)["handle"] for iface in (lab.wan_a, lab.wan_b)}
    assert lab.run("wan-profile.sh", after).rc == 0
    for iface in (lab.wan_a, lab.wan_b):
        assert_exactly(lab, iface, after)
        assert lab.netem(iface)["handle"] != handles[iface]


def test_every_exit_is_deleted_before_the_new_qdisc_is_added(lab: Lab):
    assert lab.run("wan-profile.sh", "poor").rc == 0
    start = len(lab.events())
    assert lab.run("wan-profile.sh", "good").rc == 0
    changes = [event for event in lab.events()[start:] if event.split()[:3] in (["tc", "qdisc", "del"], ["tc", "qdisc", "add"], ["tc", "qdisc", "replace"])]
    assert changes == [
        f"tc qdisc del dev {lab.wan_a} root",
        f"tc qdisc add dev {lab.wan_a} root netem delay 10ms 2ms",
        f"tc qdisc del dev {lab.wan_b} root",
        f"tc qdisc add dev {lab.wan_b} root netem delay 10ms 2ms",
    ]


def test_first_profile_on_a_fresh_exit_swallows_the_failed_delete(lab: Lab):
    r = lab.run("wan-profile.sh", "rural")
    assert r.rc == 0, r.err
    assert f"tc qdisc del dev {lab.wan_a} root" in lab.events()
    assert_exactly(lab, lab.wan_a, "rural")


def test_clear_only_deletes(lab: Lab):
    assert lab.run("wan-profile.sh", "poor").rc == 0
    start = len(lab.events())
    assert lab.run("wan-profile.sh", "clear").rc == 0
    events = lab.events()[start:]
    assert not [event for event in events if " add " in event or " replace " in event]
    assert lab.netem(lab.wan_a) is None and lab.netem(lab.wan_b) is None
    assert lab.record(lab.wan_a) is None and lab.record(lab.wan_b) is None


@pytest.mark.parametrize("mode", ["link", "loss"])
@pytest.mark.parametrize("before,profile", [("poor", "good"), ("rural", "good"), ("poor", "rural"), ("good", "poor")])
def test_outage_restores_exactly_the_profile_in_force(lab: Lab, mode, before, profile):
    assert lab.run("wan-profile.sh", before).rc == 0
    assert lab.run("wan-profile.sh", profile).rc == 0
    r = lab.run("outage.sh", "1", mode)
    assert r.rc == 0, r.err
    assert_exactly(lab, lab.wan_b, profile)
    assert_exactly(lab, lab.wan_a, profile)


def test_loss_cut_is_a_new_qdisc_with_only_the_loss(lab: Lab):
    assert lab.run("wan-profile.sh", "poor").rc == 0
    r = lab.run("outage.sh", "1", "loss")
    assert r.rc == 0, r.err
    events = lab.events()
    cut = events.index(f"tc qdisc add dev {lab.wan_b} root netem loss 100%")
    assert events[cut - 1] == f"tc qdisc del dev {lab.wan_b} root"
    assert_exactly(lab, lab.wan_b, "poor")


def test_status_reports_the_root_qdisc_and_the_record(lab: Lab):
    assert lab.run("wan-profile.sh", "rural").rc == 0
    r = lab.run("wan-profile.sh", "--status")
    assert r.rc == 0, r.err
    status = json.loads(r.out)
    assert set(status) == {lab.wan_a, lab.wan_b}
    for iface, entry in status.items():
        handle = lab.netem(iface)["handle"]
        assert entry["record"] == f"{handle} rural normal"
        root = entry["qdisc"][0]
        assert root["kind"] == "netem" and root["handle"] == handle
        assert root["options"]["rate"]["rate"] == 250000
        assert root["options"]["loss-random"]["loss"] == pytest.approx(0.01)
        assert root["options"]["delay"] == {"delay": pytest.approx(0.06), "jitter": pytest.approx(0.015), "correlation": 0}


def test_status_after_clear_has_no_record(lab: Lab):
    assert lab.run("wan-profile.sh", "clear").rc == 0
    status = json.loads(lab.run("wan-profile.sh", "--status").out)
    for entry in status.values():
        assert entry["record"] == ""
        assert entry["qdisc"][0]["kind"] != "netem"


def test_status_changes_nothing(lab: Lab):
    assert lab.run("wan-profile.sh", "poor").rc == 0
    before = {iface: lab.netem(iface) for iface in (lab.wan_a, lab.wan_b)}
    start = len(lab.events())
    assert lab.run("wan-profile.sh", "--status").rc == 0
    assert [event for event in lab.events()[start:] if event.startswith("tc ") and " show " not in event] == []
    assert before == {iface: lab.netem(iface) for iface in (lab.wan_a, lab.wan_b)}


@pytest.mark.parametrize("args", [["--status", "good"], ["good", "--status"], ["--dry-run", "--status"]])
def test_status_takes_no_profile(lab: Lab, args):
    assert lab.run("wan-profile.sh", *args).rc == 2


LIVE = json.loads((Path(__file__).parent / "fixtures" / "iproute2-6.1-netem.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("profile", ["good", "rural", "poor"])
def test_fake_tc_json_matches_the_live_iproute2_output(lab: Lab, profile):
    assert lab.run("wan-profile.sh", profile).rc == 0
    status = json.loads(lab.run("wan-profile.sh", "--status").out)
    for entry in status.values():
        root = entry["qdisc"][0]
        live = LIVE[profile][0]
        assert list(root["options"]) == list(live["options"])
        assert root["options"] == live["options"]
        assert {key: value for key, value in root.items() if key not in ("handle", "options")} == {key: value for key, value in live.items() if key not in ("handle", "options")}
