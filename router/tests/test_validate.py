from __future__ import annotations

import csv
import json
import math

import pytest

from conftest import ROUTER, Lab, posix
import validate as v

PROFILES, ALIASES = v.load_profiles(ROUTER / "profiles.conf")


def ping_text(sent=200, received=196, avg=121.3, mdev=21.0, host="10.10.3.1"):
    loss = round(100 * (sent - received) / sent)
    rtt = (f"rtt min/avg/max/mdev = {avg * 0.7:.3f}/{avg:.3f}/{avg * 1.5:.3f}/{mdev:.3f} ms\n" if received else "")
    return (f"PING {host} ({host}) 56(84) bytes of data.\n\n--- {host} ping statistics ---\n"
            f"{sent} packets transmitted, {received} received, {loss}% packet loss, time 39805ms\n{rtt}")


def iperf_udp(bps_rx: float, lost_pct: float, packets: int = 2000, new: bool = True) -> str:
    end = {"sum": {"bits_per_second": bps_rx / (1 - lost_pct / 100) if not new else bps_rx * 1.2,
                   "lost_percent": lost_pct, "packets": packets, "jitter_ms": 3.1}}
    if new:
        end["sum_sent"] = {"bits_per_second": bps_rx * 1.2, "packets": packets}
        end["sum_received"] = {"bits_per_second": bps_rx, "lost_percent": lost_pct, "packets": packets}
    return json.dumps({"start": {}, "intervals": [], "end": end})


def iperf_tcp(bps: float) -> str:
    return json.dumps({"end": {"sum_sent": {"bits_per_second": bps * 1.01}, "sum_received": {"bits_per_second": bps}}})


def by_metric(rows):
    return {r.metric: r for r in rows}


def test_parse_ping():
    p = v.parse_ping(ping_text())
    assert p["sent"] == 200 and p["received"] == 196 and p["loss_pct"] == 2.0
    assert p["avg"] == 121.3 and p["mdev"] == 21.0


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
    assert v.parse_iperf_tcp(iperf_tcp(9.4e8))["rx_bps"] == 9.4e8


def test_profile_values_are_read_exactly():
    assert PROFILES["good"] == v.Profile("good", 10.0, 2.0, None, 0.0, None)
    assert PROFILES["rural"] == v.Profile("rural", 60.0, 15.0, "normal", 1.0, 2e6)
    assert PROFILES["poor"] == v.Profile("poor", 150.0, 40.0, "normal", 5.0, 512e3)
    assert ALIASES == {"bad": "poor"}


def test_expected_values_rural():
    e = v.expected_for(PROFILES["rural"], base_rtt_ms=0.4, base_mdev_ms=0.1)
    assert e.rtt_ms == pytest.approx(0.4 + 120 + 2 * 98 * 8 / 2e6 * 1000)
    assert e.mdev_ms == pytest.approx(math.sqrt(0.01 + 2 * 15 ** 2))
    assert e.ping_loss_pct == pytest.approx(100 * (1 - 0.99 ** 2))
    assert e.udp_loss_pct == pytest.approx(1.0)
    assert e.udp_rate_bps == pytest.approx(2e6 * 1400 / 1442)


def test_expected_values_good_uniform_jitter():
    e = v.expected_for(PROFILES["good"])
    assert e.rtt_ms == 20 and e.ping_loss_pct == 0 and e.udp_rate_bps is None
    assert e.mdev_ms == pytest.approx(math.sqrt(2) * 2 / math.sqrt(3))


def test_expected_values_poor():
    e = v.expected_for(PROFILES["poor"])
    assert e.rtt_ms == pytest.approx(300 + 2 * 98 * 8 / 512e3 * 1000)
    assert e.ping_loss_pct == pytest.approx(9.75)


def test_loss_tolerance_is_binomial():
    assert v.loss_tolerance(0.0, 200) == v.LOSS_TOL_MIN_PCT
    assert v.loss_tolerance(9.75, 200) == pytest.approx(3 * math.sqrt(0.0975 * 0.9025 / 200) * 100)
    assert v.loss_tolerance(9.75, 20000) < v.loss_tolerance(9.75, 200)


def test_rural_passes():
    raw = {"ping": ping_text(avg=121.0, mdev=20.5, received=196),
           "udp_loss": iperf_udp(0.95e6, 1.1, packets=2600),
           "udp_rate": iperf_udp(1.93e6, 22.0, packets=3300), "tcp": None}
    rows = by_metric(v.evaluate(PROFILES["rural"], raw, base_rtt_ms=0.4, base_mdev_ms=0.1))
    assert {k: r.result for k, r in rows.items()} == {
        "rtt_avg_ms": "PASS", "rtt_mdev_ms": "PASS", "ping_loss_pct": "PASS",
        "udp_loss_pct": "PASS", "udp_rate_kbit": "PASS"}


def test_wrong_profile_fails():
    raw = {"ping": ping_text(avg=20.3, mdev=1.6, received=200),
           "udp_loss": iperf_udp(0.25e6, 0.0), "udp_rate": iperf_udp(9e6, 0.0)}
    rows = by_metric(v.evaluate(PROFILES["poor"], raw))
    assert {r.result for r in rows.values()} == {"FAIL"}


def test_missing_measurements_fail_and_tcp_is_info():
    rows = by_metric(v.evaluate(PROFILES["rural"], {"ping": None, "udp_loss": None, "udp_rate": None, "tcp": None}))
    assert rows["ping"].result == "FAIL" and rows["udp_rate_kbit"].result == "FAIL"
    assert rows["udp_loss_pct"].result == "FAIL"
    raw = {"ping": ping_text(avg=20.4, mdev=1.7, received=200), "udp_loss": iperf_udp(9.9e6, 0.0),
           "tcp": iperf_tcp(9.2e8)}
    rows = by_metric(v.evaluate(PROFILES["good"], raw, 0.4, 0.1))
    assert rows["tcp_rate_kbit"].result == "INFO" and "udp_rate_kbit" not in rows


def test_all_ping_lost_and_empty_iperf_output_fail():
    rows = by_metric(v.evaluate(PROFILES["rural"], {"ping": ping_text(received=0), "udp_loss": "", "udp_rate": ""}))
    assert rows["rtt_avg_ms"].result == "FAIL"
    assert rows["ping_loss_pct"].measured == 100
    assert rows["udp_loss_pct"].result == "FAIL" and rows["udp_rate_kbit"].result == "FAIL"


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
    assert switched_profiles(lab) == ["clear", "good", "rural", "poor", "clear"]
    rows = csv_rows(tmp_path)
    assert list(rows[0]) == v.CSV_FIELDS
    assert {row["result"] for row in rows} <= {"PASS", "INFO"}
    assert {row["profile"] for row in rows} == {"clear", "good", "rural", "poor"}
    events = lab.events()
    assert any(e.startswith("ping -n -q -c 200 -i 0.2 -W 2 10.10.3.1") for e in events)
    assert sum(e.endswith(" -u -l 1400 -b 1000000") for e in events) == 1
    assert sum(e.endswith(" -u -l 1400 -b 2500000") for e in events) == 1


def test_measurement_outside_tolerance_is_exit_1(lab: Lab, tmp_path):
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0",
                "--profiles", "rural", env={"FAKE_PING_AVG": "500.000"})
    assert r.rc == 1
    assert "FAIL" in {row["result"] for row in csv_rows(tmp_path)}
    assert switched_profiles(lab)[-1] == "clear"


def test_failed_iperf3_is_a_fail_row_not_a_crash(lab: Lab, tmp_path):
    lab.fake("iperf3", "#!/usr/bin/env bash\nexit 1\n")
    r = lab.run("validate-profiles.sh", "--router-ssh", "agri@router", "--out", out_dir(tmp_path), "--settle", "0",
                "--profiles", "good")
    assert r.rc == 1, (r.out, r.err)
    assert any(row["metric"] == "udp_loss_pct" and row["result"] == "FAIL" for row in csv_rows(tmp_path))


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
    assert sum(line.startswith("ping ") for line in lines) == 4
    assert [line.split()[-1] for line in lines if line.startswith("ssh ")] == ["clear", "good", "rural", "poor", "clear"]
    assert any(line.startswith("iperf3") and line.endswith("tcp_good.json") for line in lines)
    assert not lab.events() and not (tmp_path / "validation").exists()


@pytest.mark.parametrize("args", [
    [], ["--router-ssh", "-oProxyCommand=evil"], ["--router-ssh", "a b"], ["--current", "moon"],
    ["--current", "good", "--target", "10.10.3.1;id"], ["--current", "good", "--count", "0"],
    ["--current", "good", "--router-ssh", "agri@r"], ["--current", "good", "--bogus"],
    ["--router-ssh", "agri@r", "--profiles", "moon"],
])
def test_invalid_arguments(lab: Lab, args):
    r = lab.run("validate-profiles.sh", "--dry-run", *args)
    assert r.rc == 2, (r.out, r.err)
    assert not lab.events()
