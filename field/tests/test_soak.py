import importlib.util
import json

import pytest

from conftest import FIELD, LOGGER, needs_bash, posix

START = 1_800_000_000.0


def load_report():
    spec = importlib.util.spec_from_file_location("soak_report", FIELD / "soak_report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def soak_folder(tmp_path, gap_at=None, boot_at=None, offsets=None, ap_rcs=None, power_missing=False):
    folder = tmp_path / "soak"
    folder.mkdir()
    end = START + 3600
    (folder / "soak.env").write_text(f"started={START}\nended={end}\nhours=1\ninterval_s=60\nrun_id=soak-x\ncheck_ap=1\nhostname=hub\n", encoding="utf-8")
    lines = []
    for node in ("n1", "n2"):
        uptime = 100.0
        moment = START + 5
        while moment < end:
            if node == "n1" and gap_at and gap_at <= moment - START < gap_at + 120:
                if moment - START < gap_at + 10:
                    lines.append(f"{moment + 115:.3f} agri/status/n1 " + json.dumps({"node": "n1", "ts": moment, "event": "link_lost"}))
                moment += 10
                uptime += 10
                continue
            if node == "n1" and boot_at and abs(moment - START - boot_at) < 5:
                uptime = 1.0
            payload = {"node": node, "ts": moment, "uptime_s": uptime, "wifi_rssi": -55, "wifi_ps": "none", "arch": "fog", "tls": False}
            lines.append(f"{moment:.3f} agri/status/{node} {json.dumps(payload)}")
            moment += 10
            uptime += 10
    lines.append("garbage line")
    (folder / "status.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    offsets = offsets or [0.05] * 60
    ap_rcs = ap_rcs or [0] * 60
    rows = ["ts,chrony_offset_ms,chrony_leap,ap_rc,ap_wlan_running,stations_rc,stations"]
    for index, (offset, rc) in enumerate(zip(offsets, ap_rcs)):
        rows.append(f"{START + 60 * index},{offset},Normal,{rc},{'true' if rc == 0 else ''},{rc},{2 if rc == 0 else ''}")
    (folder / "samples.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    power = ["ts,battery_w,battery_status,battery_pct,rapl_j,rapl_w,missing"]
    for second in range(0, 3600, 1 if not power_missing else 2):
        power.append(f"{START + second},,,,{second * 30.0},30.0,0")
    (folder / "soak-x.csv").write_text("\n".join(power) + "\n", encoding="utf-8")
    return folder


def test_quiet_night_passes(tmp_path):
    text = load_report().report(soak_folder(tmp_path))
    assert "PASS: no disconnect, reboot, clock or AP problem" in text
    assert "| n1 | 360 | 360 | 0 | 0 | 0 | 0 |" in text
    assert "max |offset| 0.05 ms" in text and "0 of 60 samples unreachable (0.0 %)" in text
    assert "missing ratio 0.0" in text and "mean 30.0 W (rapl)" in text
    assert len(text.splitlines()) < 40


def test_disconnects_reboots_clock_ap_and_power_are_reported(tmp_path):
    folder = soak_folder(tmp_path, gap_at=600, boot_at=1805, offsets=[0.05] * 58 + [2.5, -3.0], ap_rcs=[0] * 57 + [3, 3, 3], power_missing=True)
    text = load_report().report(folder)
    assert text.count("CHECK: ") == 1
    assert "n1: 1 disconnects, longest gap 130.0 s" in text and "n1: 1 reboots" in text
    assert "clock: 2 samples above 1.0 ms" in text and "MikroTik: 3 unreachable samples (5.0 %)" in text
    assert "hub power: missing ratio 0.4999" in text
    row = next(line for line in text.splitlines() if line.startswith("| n1 |"))
    assert "| 1 | 1 | 1 | 1 |" in row


def test_report_cli_needs_a_folder(tmp_path, capsys):
    module = load_report()
    assert module.main([str(tmp_path / "none")]) == 2
    assert module.main([str(soak_folder(tmp_path))]) == 0
    assert capsys.readouterr().out.startswith("# Soak test soak-x")


@needs_bash
def test_soak_dry_run_and_arguments(lab):
    result = lab.run("soak.sh", "--hours", "9", "--dry-run")
    assert result.rc == 0, result.err
    assert "for 32400 s, one sample every 60 s" in result.out and "ap-mikrotik.sh stations" in result.out and "soak_report.py" in result.out
    assert "mosquitto_sub -h 10.30.0.2 -p 1883 -u monitor -t agri/status/+" in result.out
    for args in (["--hours", "0"], ["--hours", "25"], ["--interval-s", "1"], ["--mqtt-host", "hub.local"], ["--bogus"]):
        assert lab.run("soak.sh", *args, "--dry-run").rc == 2
    assert lab.run("soak.sh", "--hours", "1").rc == 2


@needs_bash
@pytest.mark.parametrize("expect,opened,ok", [
    ("lan", {"192.168.50.1:1883", "192.168.50.1:8883"}, True),
    ("lan", {"192.168.50.1:1883", "192.168.50.1:8883", "10.30.0.2:1883"}, False),
    ("outside", {"10.30.0.2:1883"}, True),
    ("outside", {"10.30.0.2:1883", "192.168.50.1:1883"}, False),
])
def test_probe_mode(lab, expect, opened, ok):
    (lab.tmp / "open.txt").write_text("\n".join(opened) + "\n", encoding="utf-8")
    lab.tool("timeout", '#!/usr/bin/env bash\nwhile [[ ${1:-} == -* ]]; do if [[ $1 == -k ]]; then shift 2; else shift; fi; done\nshift\n'
                        'if [[ " $* " == *" tcp-check "* ]]; then grep -qx "${@: -2:1}:${@: -1}" "$FAKE_DIR/open.txt"; exit $?; fi\nexec "$@"\n')
    result = lab.run("check-firewall.sh", "probe", "--expect", expect)
    assert (result.rc == 0) is ok, result.out
    assert ("all passed" in result.out) is ok


@needs_bash
def test_hub_mode_compares_the_live_rules(lab):
    rules = lab.run("../infra/firewall-role.sh", "hub", "--field-ap", "mikrotik", "--field-if", "enp3s0", "--cloud-address", "203.0.113.10", "--dry-run")
    docker = [line.strip() for line in rules.out.splitlines() if line.strip().startswith("-A DOCKER-USER")]
    (lab.tmp / "iptables.txt").write_text("-N DOCKER-USER\n" + "\n".join(docker) + "\n", encoding="utf-8")
    lab.tool("iptables", '#!/usr/bin/env bash\nif [ "$2" = FORWARD ]; then echo "-A FORWARD -j DOCKER-USER"; else cat "$FAKE_DIR/iptables.txt"; fi\n')
    lab.tool("ufw", '#!/usr/bin/env bash\nprintf "Status: active\\nDefault: deny (incoming), allow (outgoing), deny (routed)\\n203.0.113.10 8883/tcp on enp3s0 ALLOW FWD Anywhere on br-agri-hub\\n"\n')
    lab.tool("ip", '#!/usr/bin/env bash\necho "2: enp3s0    inet 192.168.50.1/24 brd 192.168.50.255 scope global enp3s0"\n')
    result = lab.run("check-firewall.sh", "hub", "--field-if", "enp3s0")
    assert "ok      DOCKER-USER: -A DOCKER-USER -p tcp --dport 1884 -m conntrack --ctstate DNAT ! -i wg0 -j DROP" in result.out
    assert "ok      ufw defaults: deny incoming, deny routed" in result.out and "ok      route rule for the gateway container" in result.out
    assert "FAILED" in result.out or result.rc == 0
    (lab.tmp / "iptables.txt").write_text("-N DOCKER-USER\n-A DOCKER-USER -j RETURN\n", encoding="utf-8")
    broken = lab.run("check-firewall.sh", "hub", "--field-if", "enp3s0")
    assert broken.rc == 1 and "FAILED  DOCKER-USER missing: -A DOCKER-USER -p tcp -m multiport --dports 1883,8883" in broken.out


@needs_bash
def test_check_firewall_arguments(lab):
    assert lab.run("check-firewall.sh").rc == 2
    assert lab.run("check-firewall.sh", "hub").rc == 2
    assert lab.run("check-firewall.sh", "probe", "--expect", "nowhere").rc == 2
