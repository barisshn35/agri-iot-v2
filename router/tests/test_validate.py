from __future__ import annotations

import csv
import json

import pytest

from conftest import ROUTER, Lab, posix
import validate as v

PROFILES, ALIASES = v.load_profiles(ROUTER / "profiles.conf")


def ping_text(sent=1000, received=980, avg=121.3, mdev=21.0, host="10.10.3.1"):
    loss = round(100 * (sent - received) / sent)
    rtt = (f"rtt min/avg/max/mdev = {avg * 0.7:.3f}/{avg:.3f}/{avg * 1.5:.3f}/{mdev:.3f} ms\n" if received else "")
    return (f"PING {host} ({host}) 56(84) bytes of data.\n\n--- {host} ping statistics ---\n"
            f"{sent} packets transmitted, {received} received, {loss}% packet loss, time 199805ms\n{rtt}")


def iperf_udp(bps_rx: float, lost_pct: float, packets: int = 2000, new: bool = True) -> str:
    end = {"sum": {"bits_per_second": bps_rx / (1 - lost_pct / 100) if not new else bps_rx * 1.2,
                   "lost_percent": lost_pct, "packets": packets, "jitter_ms": 3.1}}
    if new:
        end["sum_sent"] = {"bits_per_second": bps_rx * 1.2, "packets": packets}
        end["sum_received"] = {"bits_per_second": bps_rx, "lost_percent": lost_pct, "packets": packets}
    return json.dumps({"start": {}, "intervals": [], "end": end})


def by_metric(rows):
    return {r.metric: r for r in rows}


def test_parse_ping():
    p = v.parse_ping(ping_text())
    assert p["sent"] == 1000 and p["received"] == 980 and p["loss_pct"] == 2.0
    assert p["avg"] == 121.3


def test_parse_ping_all_lost_and_garbage():
    p = v.parse_ping(ping_text(received=0))
    assert p["loss_pct"] == 100 and p["avg"] is None
    with pytest.raises(ValueError):
        v.parse_ping("ping: connect: Network is unreachable")


@pytest.mark.parametrize("new", [True, False])
def test_parse_iperf_udp_old_and_new(new):
    u = v.parse_iperf_udp(iperf_udp(1.9e6, 5.0, 1500, new=new))
    assert u["packets"] == 1500 and u["lost_pct"] == 5.0
    assert u["rx_bps"] == pytest.approx(1.9e6)


def test_parse_iperf_errors():
    with pytest.raises(ValueError, match="unable to connect"):
        v.parse_iperf_udp(json.dumps({"start": {}, "end": {}, "error": "unable to connect to server"}))
    with pytest.raises(ValueError):
        v.parse_iperf_udp(json.dumps({"end": {"sum": {}}}))


def test_profile_values_are_read_exactly():
    assert PROFILES["good"] == v.Profile("good", 10.0, 2.0, None, 0.0, None)
    assert PROFILES["rural"] == v.Profile("rural", 60.0, 15.0, "normal", 1.0, 2e6)
    assert PROFILES["poor"] == v.Profile("poor", 150.0, 40.0, "normal", 5.0, 512e3)
    assert ALIASES == {"bad": "poor"}


@pytest.mark.parametrize("delay, lower, upper", [(10.0, 18.0, 22.0), (60.0, 108.0, 132.0), (150.0, 270.0, 330.0)])
def test_rtt_bounds_are_twice_the_delay_within_ten_percent(delay, lower, upper):
    assert v.rtt_bounds(delay) == pytest.approx((2 * delay, lower, upper))


@pytest.mark.parametrize("one_way, q", [(0.0, 0.0), (0.01, 0.0199), (0.05, 0.0975), (1.0, 1.0)])
def test_round_trip_loss(one_way, q):
    assert v.round_trip_loss(one_way) == pytest.approx(q)


@pytest.mark.parametrize("q, lower, upper", [(0.0199, 0.01290, 0.03057), (0.0975, 0.08062, 0.11746)])
def test_wilson_interval_for_a_thousand_pings(q, lower, upper):
    assert v.wilson_interval(q, 1000) == pytest.approx((lower, upper), abs=2e-5)


def test_wilson_interval_with_no_expected_loss_starts_at_zero():
    lower, upper = v.wilson_interval(0.0, 1000)
    assert lower == 0.0
    assert upper == pytest.approx(3.8416 / 1003.8416)


def test_wilson_interval_narrows_with_more_packets_and_needs_packets():
    small = v.wilson_interval(0.05, 100)
    large = v.wilson_interval(0.05, 10000)
    assert small[1] - small[0] > large[1] - large[0]
    with pytest.raises(ValueError):
        v.wilson_interval(0.05, 0)


@pytest.mark.parametrize("rate, one_way, offered, floor", [(2e6, 0.01, 2.4e6, 1.782e6), (512e3, 0.05, 614400.0, 437760.0)])
def test_udp_offer_and_floor(rate, one_way, offered, floor):
    assert v.udp_offered_bps(rate) == pytest.approx(offered)
    assert v.udp_floor_bps(rate, one_way) == pytest.approx(floor)


def test_rural_passes_with_the_values_of_the_profile():
    rows = by_metric(v.evaluate(PROFILES["rural"], {"ping": ping_text(avg=121.0, received=980), "udp": iperf_udp(1.94e6, 1.0)}))
    assert {k: r.result for k, r in rows.items()} == {"rtt_avg_ms": "PASS", "rt_loss_pct": "PASS", "udp_rx_kbit": "PASS"}
    assert (rows["rtt_avg_ms"].target, rows["rtt_avg_ms"].lower, rows["rtt_avg_ms"].upper) == pytest.approx((120.0, 108.0, 132.0))
    assert rows["rt_loss_pct"].target == pytest.approx(1.99)
    assert (rows["rt_loss_pct"].lower, rows["rt_loss_pct"].upper) == pytest.approx((1.290, 3.057), abs=2e-3)
    assert rows["udp_rx_kbit"].lower == pytest.approx(1782.0) and rows["udp_rx_kbit"].upper is None


@pytest.mark.parametrize("avg, result", [(107.9, "FAIL"), (108.0, "PASS"), (132.0, "PASS"), (132.1, "FAIL")])
def test_rtt_edges(avg, result):
    rows = by_metric(v.evaluate(PROFILES["rural"], {"ping": ping_text(avg=avg), "udp": None}))
    assert rows["rtt_avg_ms"].result == result


@pytest.mark.parametrize("received, result", [(988, "FAIL"), (987, "PASS"), (970, "PASS"), (969, "FAIL")])
def test_rural_loss_edges(received, result):
    rows = by_metric(v.evaluate(PROFILES["rural"], {"ping": ping_text(received=received), "udp": None}))
    assert rows["rt_loss_pct"].result == result


@pytest.mark.parametrize("received, result", [(1000, "PASS"), (997, "PASS"), (996, "FAIL")])
def test_no_loss_profile_accepts_only_up_to_the_top_of_the_interval(received, result):
    rows = by_metric(v.evaluate(PROFILES["good"], {"ping": ping_text(received=received, avg=20.0), "udp": None}))
    assert rows["rt_loss_pct"].result == result
    assert rows["rt_loss_pct"].lower == 0.0


@pytest.mark.parametrize("rx, result", [(437759.0, "FAIL"), (437761.0, "PASS"), (500000.0, "PASS")])
def test_poor_bandwidth_floor(rx, result):
    rows = by_metric(v.evaluate(PROFILES["poor"], {"ping": None, "udp": iperf_udp(rx, 5.0)}))
    assert rows["udp_rx_kbit"].result == result


def test_profile_without_a_rate_reports_bandwidth_as_info():
    rows = by_metric(v.evaluate(PROFILES["good"], {"ping": ping_text(received=1000, avg=20.0), "udp": iperf_udp(9.4e7, 0.0)}))
    row = rows["udp_rx_kbit"]
    assert row.result == "info" and row.measured == pytest.approx(94000.0)
    assert row.target is None and row.lower is None and row.upper is None


def test_profile_without_a_rate_stays_info_when_iperf_fails(capsys):
    rows = by_metric(v.evaluate(PROFILES["good"], {"ping": ping_text(received=1000, avg=20.0), "udp": ""}))
    assert rows["udp_rx_kbit"].result == "info" and rows["udp_rx_kbit"].measured is None
    assert "good" in capsys.readouterr().err


def test_thresholds_follow_profiles_conf(tmp_path):
    conf = tmp_path / "profiles.conf"
    conf.write_text("slow 200ms - - 2% 1mbit\n", encoding="utf-8")
    profile = v.load_profiles(conf)[0]["slow"]
    rows = by_metric(v.evaluate(profile, {"ping": None, "udp": None}))
    assert rows["rtt_avg_ms"].target == pytest.approx(400.0)
    assert rows["rt_loss_pct"].target == pytest.approx(100 * (1 - 0.98 ** 2))
    assert rows["udp_rx_kbit"].lower == pytest.approx(0.9 * 1000 * 0.98)


def test_missing_measurements_fail():
    rows = by_metric(v.evaluate(PROFILES["rural"], {"ping": None, "udp": None}))
    assert {r.result for r in rows.values()} == {"FAIL"}
    assert all(r.measured is None for r in rows.values())


def test_all_ping_lost_and_empty_iperf_output_fail():
    rows = by_metric(v.evaluate(PROFILES["rural"], {"ping": ping_text(received=0), "udp": ""}))
    assert rows["rtt_avg_ms"].result == "FAIL"
    assert rows["rt_loss_pct"].measured == 100 and rows["rt_loss_pct"].result == "FAIL"
    assert rows["udp_rx_kbit"].result == "FAIL"


def out_dir(tmp_path):
    return posix(tmp_path / "validation")


def csv_rows(tmp_path):
    with (tmp_path / "validation" / "testbed-validation.csv").open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def switched_profiles(lab: Lab):
    return [e.split()[-1] for e in lab.events() if e.startswith("ssh ")]


def test_measures_every_profile_writes_csv_and_passes(lab: Lab, tmp_path):
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0")
    assert r.rc == 0, (r.out, r.err)
    assert switched_profiles(lab) == ["good", "rural", "poor", "clear"]
    rows = csv_rows(tmp_path)
    assert list(rows[0]) == ["profile", "metric", "target", "measured", "lower", "upper", "result"]
    assert {(row["profile"], row["metric"], row["result"]) for row in rows} == {
        ("good", "rtt_avg_ms", "PASS"), ("good", "rt_loss_pct", "PASS"), ("good", "udp_rx_kbit", "info"),
        ("rural", "rtt_avg_ms", "PASS"), ("rural", "rt_loss_pct", "PASS"), ("rural", "udp_rx_kbit", "PASS"),
        ("poor", "rtt_avg_ms", "PASS"), ("poor", "rt_loss_pct", "PASS"), ("poor", "udp_rx_kbit", "PASS"),
    }
    events = lab.events()
    assert sum(e.startswith("ping -n -q -c 1000 -i 0.2 -W 2 10.10.3.1") for e in events) == 3
    iperf = [e for e in events if e.startswith("iperf3 ")]
    assert len(iperf) == 3 and all(" -t 20 " in e and " -u " in e for e in iperf)
    assert [e.split()[-1] for e in iperf] == ["100000000", "2400000", "614400"]


def test_measurement_outside_the_range_is_exit_1(lab: Lab, tmp_path):
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0",
                "--profiles", "rural", env={"FAKE_PING_AVG": "500.000"})
    assert r.rc == 1
    assert "FAIL" in {row["result"] for row in csv_rows(tmp_path)}
    assert switched_profiles(lab)[-1] == "clear"


def test_bandwidth_below_the_floor_is_exit_1(lab: Lab, tmp_path):
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0",
                "--profiles", "rural", env={"FAKE_IPERF_RX": "1000000"})
    assert r.rc == 1
    assert [row["result"] for row in csv_rows(tmp_path) if row["metric"] == "udp_rx_kbit"] == ["FAIL"]


def test_failed_iperf3_is_a_fail_row_not_a_crash(lab: Lab, tmp_path):
    lab.fake("iperf3", "#!/usr/bin/env bash\nexit 1\n")
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0",
                "--profiles", "rural")
    assert r.rc == 1, (r.out, r.err)
    assert any(row["metric"] == "udp_rx_kbit" and row["result"] == "FAIL" for row in csv_rows(tmp_path))


def test_failed_iperf3_on_a_profile_without_a_rate_is_not_a_fail(lab: Lab, tmp_path):
    lab.fake("iperf3", "#!/usr/bin/env bash\nexit 1\n")
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0",
                "--profiles", "good")
    assert r.rc == 0, (r.out, r.err)
    assert [row["result"] for row in csv_rows(tmp_path) if row["metric"] == "udp_rx_kbit"] == ["info"]
    assert "good" in r.err


def test_failed_switch_stops_and_is_exit_1(lab: Lab, tmp_path):
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0",
                env={"FAKE_SSH_FAIL": "1"})
    assert r.rc == 1
    assert not [e for e in lab.events() if e.startswith("ping ")]


def test_current_profile_without_ssh(lab: Lab, tmp_path):
    (lab.tmp / "remote_profile").write_text("poor\n", encoding="utf-8")
    r = lab.run("validate-profiles.sh", "--current", "bad", "--out", out_dir(tmp_path))
    assert r.rc == 0, (r.out, r.err)
    assert switched_profiles(lab) == []
    assert {row["profile"] for row in csv_rows(tmp_path)} == {"poor"}


def test_dry_run_prints_the_plan_only(lab: Lab, tmp_path):
    r = lab.run("validate-profiles.sh", "--dry-run", "--router-ssh", "agri@router", "--out", out_dir(tmp_path))
    assert r.rc == 0, r.err
    lines = r.out.splitlines()
    pings = [line for line in lines if line.startswith("ping ")]
    assert len(pings) == 3 and all(" -c 1000 " in line for line in pings)
    assert [line.split()[-1] for line in lines if line.startswith("ssh ")] == ["good", "rural", "poor", "clear"]
    iperf = [line for line in lines if line.startswith("iperf3")]
    assert len(iperf) == 3 and all(" -u " in line and " -t 20 " in line for line in iperf)
    assert any(" -b 2400000 " in line and line.endswith("udp_rural.json") for line in iperf)
    assert any(" -b 614400 " in line and line.endswith("udp_poor.json") for line in iperf)
    assert not lab.events() and not (tmp_path / "validation").exists()


@pytest.mark.parametrize("args", [
    [], ["--router-ssh", "-oProxyCommand=evil"], ["--router-ssh", "a b"], ["--current", "moon"],
    ["--current", "good", "--target", "10.10.3.1;id"], ["--current", "good", "--count", "0"],
    ["--current", "good", "--router-ssh", "agri@r"], ["--current", "good", "--bogus"],
    ["--router-ssh", "agri@r", "--profiles", "moon"], ["--current", "good", "--udp-time", "19"],
    ["--current", "good", "--no-limit-udp-bps", "0"],
])
def test_invalid_arguments(lab: Lab, args):
    r = lab.run("validate-profiles.sh", "--dry-run", *args)
    assert r.rc == 2, (r.out, r.err)
    assert not lab.events()
