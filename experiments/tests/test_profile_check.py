from __future__ import annotations

import copy
import json

import pytest
from conftest import netem_root, netem_status, netem_status_data, one_run_matrix

from agri_exp import collect
from agri_exp.envconfig import PROFILES_CONF
from agri_exp.remote import Result


def check(profile, text, rc=0, stderr=""):
    return collect.check_profile(profile, Result(rc, text, stderr), PROFILES_CONF)


def edited(profile, change):
    data = copy.deepcopy(netem_status_data(profile))
    change(data)
    return json.dumps(data)


def test_real_profiles_conf_is_parsed():
    profiles = collect.load_profiles(PROFILES_CONF)
    assert profiles["good"] == {"name": "good", "delay_ms": 10.0, "jitter_ms": 2.0, "distribution": None, "loss_pct": 0.0, "rate_kbit": None, "limit": 1000}
    assert profiles["rural"] == {"name": "rural", "delay_ms": 60.0, "jitter_ms": 15.0, "distribution": "normal", "loss_pct": 1.0, "rate_kbit": 2000.0, "limit": 1000}
    assert profiles["poor"] == {"name": "poor", "delay_ms": 150.0, "jitter_ms": 40.0, "distribution": "normal", "loss_pct": 5.0, "rate_kbit": 512.0, "limit": 1000}
    assert profiles["bad"] == profiles["poor"]


@pytest.mark.parametrize("profile", ["good", "rural", "poor", "bad"])
def test_matching_state_passes(profile):
    result = check(profile, netem_status(profile))
    assert result["status"] == "pass", result["detail"]
    assert "ens224" in result["detail"] and "ens256" in result["detail"]
    assert set(result["exits"]) == {"ens224", "ens256"}


def test_pilot_leftover_rate_after_poor_fails_like_the_live_run():
    def stale_rate(data):
        for entry in data.values():
            entry["qdisc"][0]["options"]["rate"] = {"rate": 64000, "packetoverhead": 0, "cellsize": 0, "cell_overhead": 0}

    result = check("good", edited("good", stale_rate))
    assert result["status"] == "fail"
    assert "ens224 rate_kbit 512.0, expected None" in result["detail"]
    assert "ens256 rate_kbit 512.0, expected None" in result["detail"]


def test_leftover_distribution_fails_through_the_record():
    def stale_distribution(data):
        for entry in data.values():
            entry["record"] = entry["record"].replace(" -", " normal")

    result = check("good", edited("good", stale_distribution))
    assert result["status"] == "fail"
    assert "distribution normal, expected None" in result["detail"]


def test_qdisc_changed_after_the_add_fails():
    def other_handle(data):
        data["ens256"]["qdisc"][0]["handle"] = "8009:"

    result = check("rural", edited("rural", other_handle))
    assert result["status"] == "fail"
    assert "ens256 qdisc 8009: is not the one added last (8002:)" in result["detail"]
    assert "ens224" not in result["detail"]


def test_missing_record_fails():
    def no_record(data):
        data["ens224"]["record"] = ""

    assert "ens224 no record of the last add" in check("poor", edited("poor", no_record))["detail"]


def test_record_of_another_profile_fails():
    def recorded_as_rural(data):
        for entry in data.values():
            entry["record"] = entry["record"].replace("poor", "rural")

    assert "added as rural, expected poor" in check("poor", edited("poor", recorded_as_rural))["detail"]


@pytest.mark.parametrize(
    ("profile", "applied", "field"),
    [("good", "poor", "delay_ms"), ("rural", "poor", "rate_kbit"), ("poor", "good", "loss_pct"), ("poor", "rural", "jitter_ms")],
)
def test_other_profile_fails_with_the_reason(profile, applied, field):
    result = check(profile, netem_status(applied))
    assert result["status"] == "fail"
    assert field in result["detail"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda options: options.update(limit=500), "limit 500, expected 1000"),
        (lambda options: options["delay"].update(correlation=0.25), "unexpected delay correlation 0.25"),
        (lambda options: options.update({"loss-random": {"loss": 0.0, "correlation": 0.1}}), "unexpected loss correlation 0.1"),
        (lambda options: options.update(ecn=True), "unexpected ecn True"),
        (lambda options: options.update(gap=5), "unexpected gap 5"),
        (lambda options: options.update(duplicate={"duplicate": 0.01, "correlation": 0}), "unexpected option duplicate"),
        (lambda options: options.update(slot={"min-delay": 0.001}), "unexpected option slot"),
        (lambda options: options.update(rate={"rate": 0, "packetoverhead": 14, "cellsize": 0, "cell_overhead": 0}), "unexpected rate packetoverhead 14"),
        (lambda options: options["delay"].update(extra=1), "unexpected delay extra"),
    ],
)
def test_every_extra_parameter_fails(change, reason):
    def apply(data):
        change(data["ens224"]["qdisc"][0]["options"])

    result = check("good", edited("good", apply))
    assert result["status"] == "fail"
    assert f"ens224 {reason}" in result["detail"]


def test_seed_is_allowed():
    def seeded(data):
        for entry in data.values():
            entry["qdisc"][0]["options"]["seed"] = 1234

    assert check("good", edited("good", seeded))["status"] == "pass"


def test_one_exit_different_fails_and_names_it():
    def slower(data):
        data["ens256"]["qdisc"][0]["options"]["delay"]["delay"] = 0.150

    result = check("good", edited("good", slower))
    assert result["status"] == "fail"
    assert "ens256 delay_ms 150.0, expected 10.0" in result["detail"]
    assert "ens224" not in result["detail"]


def test_root_that_is_not_netem_fails():
    def cleared(data):
        data["ens224"]["qdisc"] = [{"kind": "fq_codel", "handle": "0:", "root": True, "options": {}}]
        data["ens224"]["record"] = ""

    assert "ens224 root qdisc fq_codel, expected netem" in check("good", edited("good", cleared))["detail"]


@pytest.mark.parametrize("text", ["", "[]", "{}", json.dumps({"ens224": {"record": "", "qdisc": [netem_root("8001:", 0.01, 0.002, 0, 0)]}})])
def test_wrong_shape_or_number_of_exits_fails(text):
    result = check("good", text)
    assert result["status"] == "fail"


def test_status_failure_fails():
    result = check("good", "", rc=1, stderr="sudo: a password is required")
    assert result["status"] == "fail"
    assert "a password is required" in result["detail"]


def test_unknown_or_unreadable_table_fails(tmp_path):
    assert check("windy", netem_status("good"))["status"] == "fail"
    assert collect.check_profile("good", Result(0, netem_status("good")), tmp_path / "none.conf")["status"] == "fail"


def test_clean_run_records_pass_right_after_the_profile(rig):
    status, _, meta = rig.run_single(one_run_matrix(profile=["poor"]))
    assert status == "ok"
    assert meta["profile_check"]["status"] == "pass"
    texts = rig.testbed.texts()
    at = next(index for index, text in enumerate(texts) if text.endswith("wan-profile.sh --status"))
    assert texts[at - 1].endswith("wan-profile.sh poor")
    assert "switch-placement.sh" in texts[at + 1]


def test_mismatch_fails_the_run_before_the_measurement(rig):
    rig.testbed.tc_answer = Result(0, netem_status("good"))
    status, run_dir, meta = rig.run_single(one_run_matrix(profile=["poor"]))
    assert status == "failed"
    assert meta["profile_check"]["status"] == "fail"
    assert "network profile not as planned before the measurement" in meta["error"]
    assert "delay_ms" in meta["error"]
    phases = [phase for _, phase in rig.phases]
    assert phases[-1] == "profile"
    assert "measure" not in phases and "reset" not in phases
    assert meta["window"] is None
    assert not (run_dir / "results.csv").exists()


def test_unreadable_status_fails_the_run(rig):
    rig.testbed.tc_answer = Result(255, "", "connection closed")
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    assert meta["profile_check"]["status"] == "fail"
    assert "measure" not in [phase for _, phase in rig.phases]


def test_run_stopped_before_the_check_records_skipped(rig):
    rig.testbed.fail_on = {"wan-profile.sh good": Result(1, "", "tc failed")}
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "failed"
    assert meta["profile_check"]["status"] == "skipped"


def test_dry_run_prints_the_read_and_does_not_judge(tmp_path):
    from conftest import EXPERIMENTS

    from agri_exp.cli import main

    lines = []
    assert main([str(EXPERIMENTS / "matrices" / "pilot.yml"), "--dry-run", "--env", str(EXPERIMENTS / "env.example.yml"), "--data", str(tmp_path / "d")], out=lines.append) == 0
    assert any(line.endswith("wan-profile.sh --status") for line in lines)
