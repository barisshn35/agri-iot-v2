from __future__ import annotations

import re

import pytest
from conftest import netem_lines, one_run_matrix

from agri_exp import collect
from agri_exp.envconfig import PROFILES_CONF
from agri_exp.remote import Result


def check(profile, text, rc=0, stderr=""):
    return collect.check_profile(profile, Result(rc, text, stderr), PROFILES_CONF)


def test_real_profiles_conf_is_parsed():
    profiles = collect.load_profiles(PROFILES_CONF)
    assert profiles["good"] == {"delay_ms": 10.0, "jitter_ms": 2.0, "loss_pct": 0.0, "rate_kbit": None}
    assert profiles["rural"] == {"delay_ms": 60.0, "jitter_ms": 15.0, "loss_pct": 1.0, "rate_kbit": 2000.0}
    assert profiles["poor"] == {"delay_ms": 150.0, "jitter_ms": 40.0, "loss_pct": 5.0, "rate_kbit": 512.0}
    assert profiles["bad"] == profiles["poor"]


@pytest.mark.parametrize("profile", ["good", "rural", "poor"])
def test_matching_state_passes(profile):
    result = check(profile, netem_lines(profile))
    assert result["status"] == "pass"
    assert "ens224" in result["detail"] and "ens256" in result["detail"]


def test_decimal_output_of_older_tc_passes():
    line = "qdisc netem 8001: dev {} root refcnt 2 limit 1000 delay 60.0ms  15.0ms loss 1% rate 2000Kbit\n"
    assert check("rural", line.format("a") + line.format("b"))["status"] == "pass"


@pytest.mark.parametrize(
    ("profile", "applied", "field"),
    [("good", "poor", "delay_ms"), ("rural", "poor", "rate_kbit"), ("poor", "good", "loss_pct"), ("poor", "rural", "jitter_ms")],
)
def test_other_profile_fails_with_the_reason(profile, applied, field):
    result = check(profile, netem_lines(applied))
    assert result["status"] == "fail"
    assert field in result["detail"]


def test_one_exit_different_fails_and_names_it():
    text = netem_lines("good").replace("dev ens256 root refcnt 2 limit 1000 delay 10ms  2ms", "dev ens256 root refcnt 2 limit 1000 delay 150ms  2ms")
    result = check("good", text)
    assert result["status"] == "fail"
    assert "ens256" in result["detail"]
    assert "ens224" not in result["detail"]


def test_rate_limit_not_in_the_profile_fails():
    text = netem_lines("good").replace("2ms\n", "2ms rate 2Mbit\n")
    assert "rate_kbit" in check("good", text)["detail"]


@pytest.mark.parametrize(
    "text",
    ["", "qdisc noqueue 0: dev lo root refcnt 2\n", "qdisc netem 8001: dev ens224 root refcnt 2 limit 1000 delay 10ms  2ms\n"],
)
def test_wrong_number_of_exits_fails(text):
    result = check("good", text)
    assert result["status"] == "fail"
    assert "2 exits" in result["detail"]


def test_tc_failure_fails():
    result = check("good", "", rc=127, stderr="tc: not found")
    assert result["status"] == "fail"
    assert "tc: not found" in result["detail"]


def test_unknown_or_unreadable_table_fails(tmp_path):
    assert check("windy", netem_lines("good"))["status"] == "fail"
    assert collect.check_profile("good", Result(0, netem_lines("good")), tmp_path / "none.conf")["status"] == "fail"


def test_clean_run_records_pass_right_after_the_profile(rig):
    status, _, meta = rig.run_single(one_run_matrix(profile=["poor"]))
    assert status == "ok"
    assert meta["profile_check"]["status"] == "pass"
    texts = rig.testbed.texts()
    at = texts.index("tc qdisc show")
    assert "wan-profile.sh poor" in texts[at - 1]
    assert "switch-placement.sh" in texts[at + 1]


def test_mismatch_makes_the_run_invalid_with_the_reason(rig):
    rig.testbed.tc_answer = Result(0, netem_lines("good"))
    status, run_dir, meta = rig.run_single(one_run_matrix(profile=["poor"]))
    assert status == "invalid"
    assert meta["profile_check"]["status"] == "fail"
    assert "network profile not as planned" in meta["error"]
    assert "delay_ms" in meta["error"]
    assert (run_dir / "results.csv").exists()


def test_unreadable_tc_makes_the_run_invalid(rig):
    rig.testbed.tc_answer = Result(255, "", "connection closed")
    status, _, meta = rig.run_single(one_run_matrix())
    assert status == "invalid"
    assert meta["profile_check"]["status"] == "fail"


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
    assert any(line.endswith("$ tc qdisc show") for line in lines)


TC_SAMPLES = {
    "good": "qdisc netem 8001: dev ens224 root refcnt 2 limit 1000 delay 10ms  2ms\nqdisc netem 8002: dev ens256 root refcnt 2 limit 1000 delay 10ms  2ms\n",
    "rural": "qdisc netem 8003: dev ens224 root refcnt 2 limit 1000 delay 60ms  15ms loss 1% rate 2Mbit\nqdisc netem 8004: dev ens256 root refcnt 2 limit 1000 delay 60ms  15ms loss 1% rate 2Mbit\n",
    "poor": "qdisc netem 8005: dev ens224 root refcnt 2 limit 1000 delay 150ms  40ms loss 5% rate 512Kbit\nqdisc netem 8006: dev ens256 root refcnt 2 limit 1000 delay 150ms  40ms loss 5% rate 512Kbit\n",
}
TC_CLEAR = "qdisc noqueue 0: dev lo root refcnt 2\nqdisc fq_codel 0: dev ens224 root refcnt 2 limit 10240p flows 1024 quantum 1514\nqdisc fq_codel 0: dev ens256 root refcnt 2 limit 10240p flows 1024 quantum 1514\n"


@pytest.mark.parametrize("profile, jitter_ms, rate_kbit", [("good", 2.0, None), ("rural", 15.0, 2000.0), ("poor", 40.0, 512.0)])
def test_sample_tc_output_gives_jitter_and_rate(profile, jitter_ms, rate_kbit):
    parsed = collect.parse_netem(TC_SAMPLES[profile])
    assert sorted(parsed) == ["ens224", "ens256"]
    for values in parsed.values():
        assert values["jitter_ms"] == jitter_ms
        assert values["rate_kbit"] == rate_kbit


@pytest.mark.parametrize("profile", ["good", "rural", "poor"])
def test_sample_tc_output_shows_the_default_limit_and_passes(profile):
    assert re.findall(r"qdisc netem \S+ dev \S+ root refcnt 2 limit (\d+) ", TC_SAMPLES[profile]) == ["1000", "1000"]
    assert check(profile, TC_SAMPLES[profile])["status"] == "pass"


def test_sample_tc_output_of_clear_has_no_netem():
    assert collect.parse_netem(TC_CLEAR) == {}
    assert check("good", TC_CLEAR)["status"] == "fail"
