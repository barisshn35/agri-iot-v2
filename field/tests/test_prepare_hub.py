import re

import pytest

from conftest import FIELD, LOGGER, REPO, needs_bash, posix

TEMPLATES = FIELD / "templates"
ARGS = ("--wifi-if", "wlan0", "--uplink-if", "eth0")
PSK = "field-wifi-pass-123"


def psk_file(lab):
    path = lab.tmp / "psk.txt"
    path.write_text(PSK + "\n", encoding="utf-8", newline="\n")
    return posix(path)


def apply(lab, *extra):
    rules = lab.tmp / "after.rules"
    if not rules.exists():
        rules.write_text("*filter\nCOMMIT\n", encoding="utf-8", newline="\n")
    return lab.run("prepare-hub.sh", *ARGS, "--skip-base", *extra)


def written(lab, relative):
    return (lab.tmp / "root" / relative).read_text(encoding="utf-8")


@needs_bash
@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--wifi-if", "wlan0"],
        ["--uplink-if", "eth0"],
        ["--wifi-if", "wlan0", "--uplink-if", "wlan0"],
        [*ARGS, "--channel", "14"],
        [*ARGS, "--channel", "x"],
        [*ARGS, "--n1-mac", "nope"],
        [*ARGS, "--bogus"],
    ],
)
def test_argument_validation(lab, args):
    assert lab.run("prepare-hub.sh", *args, "--dry-run").rc == 2


@needs_bash
def test_dry_run_changes_nothing_and_reads_the_real_templates(lab):
    result = lab.run("prepare-hub.sh", *ARGS, "--skip-base", "--dry-run")
    assert result.rc == 0, result.err
    assert not (lab.tmp / "root").exists()
    assert not [event for event in lab.events() if not event.startswith("dpkg")]
    assert "dry-run: nothing was changed" in result.out


@needs_bash
def test_dry_run_with_the_base_template_runs(lab):
    result = lab.run("prepare-hub.sh", *ARGS, "--dry-run")
    assert result.rc == 0, result.err
    assert "allow 192.168.50.0/24" in result.out
    assert "--ntp-server" not in result.err


@needs_bash
def test_real_run_needs_a_password(lab):
    assert apply(lab).rc == 2


@needs_bash
def test_short_password_is_refused(lab):
    path = lab.tmp / "psk.txt"
    path.write_text("short\n", encoding="utf-8", newline="\n")
    assert lab.run("prepare-hub.sh", *ARGS, "--skip-base", "--psk-file", posix(path)).rc == 2


@needs_bash
def test_access_point_settings(lab):
    result = apply(lab, "--psk-file", psk_file(lab), "--channel", "11")
    assert result.rc == 0, result.err
    conf = written(lab, "etc/hostapd/hostapd.conf")
    for line in ("interface=wlan0", "ssid=test field ssid", "hw_mode=g", "channel=11", "country_code=TR", "ieee80211n=1", "ht_capab=", "wpa=2", "wpa_key_mgmt=WPA-PSK", "rsn_pairwise=CCMP", "ieee80211w=0", f"wpa_passphrase={PSK}"):
        assert line in conf.splitlines()
    assert "@" not in conf
    assert "HT40" not in conf
    assert not [line for line in conf.splitlines() if line.startswith(("ieee80211ac", "ieee80211ax", "vht_", "he_"))]


@needs_bash
def test_password_never_reaches_the_output(lab):
    result = apply(lab, "--psk-file", psk_file(lab))
    assert PSK not in result.out + result.err
    assert PSK not in "\n".join(lab.events())


@needs_bash
def test_dhcp_gives_fixed_leases_and_no_gateway(lab):
    apply(lab, "--psk-file", psk_file(lab), "--n1-mac", "aa:bb:cc:dd:ee:01", "--n2-mac", "aa:bb:cc:dd:ee:02")
    conf = written(lab, "etc/dnsmasq.d/agri-field.conf").splitlines()
    assert "interface=wlan0" in conf
    assert "port=0" in conf
    assert "dhcp-host=aa:bb:cc:dd:ee:01,192.168.50.10,n1" in conf
    assert "dhcp-host=aa:bb:cc:dd:ee:02,192.168.50.11,n2" in conf
    assert "dhcp-option=option:router" in conf
    assert "dhcp-option=option:dns-server" in conf
    assert "dhcp-option=option:ntp-server,192.168.50.1" in conf


@needs_bash
def test_dnsmasq_configuration_is_written_before_the_package_is_installed(lab):
    lab.tool("dpkg", '#!/usr/bin/env bash\n[ "${2:-}" != dnsmasq ]\n')
    lab.tool("apt-get", '#!/usr/bin/env bash\nif [ -f "$FAKE_DIR/root/etc/dnsmasq.d/agri-field.conf" ]; then state=present; else state=absent; fi\nprintf \'apt-get %s config=%s\\n\' "$*" "$state" >> "$FAKE_DIR/events.log"\n')
    result = apply(lab, "--psk-file", psk_file(lab), "--n1-mac", "aa:bb:cc:dd:ee:01")
    assert result.rc == 0, result.err
    installs = [event for event in lab.events() if event.startswith("apt-get") and " install " in event]
    assert installs == ["apt-get install -y -q dnsmasq config=present"]
    assert "port=0" in written(lab, "etc/dnsmasq.d/agri-field.conf").splitlines()
    assert "dhcp-host=aa:bb:cc:dd:ee:01,192.168.50.10,n1" in written(lab, "etc/dnsmasq.d/agri-field.conf").splitlines()
    assert "systemctl restart dnsmasq" in lab.events()
    assert result.out.count("writing: /etc/dnsmasq.d/agri-field.conf") == 1


@needs_bash
def test_installed_dnsmasq_keeps_its_configuration_step(lab):
    result = apply(lab, "--psk-file", psk_file(lab))
    assert result.rc == 0, result.err
    assert not [event for event in lab.events() if event.startswith("apt-get")]
    assert "dnsmasq configuration first" not in result.out
    assert "systemctl restart dnsmasq" in lab.events()


def write_netplan(lab, text):
    folder = lab.tmp / "root" / "etc" / "netplan"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "50-cloud-init.yaml").write_text(text, encoding="utf-8", newline="\n")


@needs_bash
@pytest.mark.parametrize("name", ["wlan0", '"wlan0"'])
def test_netplan_wifi_on_the_access_point_interface_stops_the_run(lab, name):
    write_netplan(lab, f"network:\n  version: 2\n  ethernets:\n    eth0:\n      dhcp4: true\n  wifis:\n    {name}:\n      dhcp4: true\n      access-points:\n        home: {{password: x}}\n")
    for extra in ((), ("--dry-run",)):
        result = apply(lab, "--psk-file", psk_file(lab), *extra)
        assert result.rc == 1
        assert "/etc/netplan/50-cloud-init.yaml configures wlan0 under wifis:" in result.err
        assert "netplan apply" in result.err
    assert not (lab.tmp / "root" / "etc" / "hostapd").exists()
    assert not lab.events()


@needs_bash
@pytest.mark.parametrize(
    "text",
    [
        "network:\n  version: 2\n  ethernets:\n    eth0:\n      dhcp4: true\n",
        "network:\n  version: 2\n  wifis:\n    wlan1:\n      dhcp4: true\n  ethernets:\n    wlan0:\n      dhcp4: false\n",
        "network:\n  version: 2\n  ethernets:\n    eth0:\n      dhcp4: true\n#  wifis:\n#    wlan0:\n#      dhcp4: true\n",
    ],
)
def test_netplan_without_the_access_point_interface_under_wifis_passes(lab, text):
    write_netplan(lab, text)
    result = apply(lab, "--psk-file", psk_file(lab))
    assert result.rc == 0, result.err
    assert "wifis:" not in result.err


@needs_bash
def test_static_address_and_network_manager(lab):
    apply(lab, "--psk-file", psk_file(lab))
    network = written(lab, "etc/systemd/network/10-agri-field.network")
    assert "Name=wlan0" in network and "Address=192.168.50.1/24" in network and "ConfigureWithoutCarrier=yes" in network
    assert "interface-name:wlan0" in written(lab, "etc/NetworkManager/conf.d/agri-field.conf")


@needs_bash
def test_sleep_and_lid_are_disabled(lab):
    apply(lab, "--psk-file", psk_file(lab))
    logind = written(lab, "etc/systemd/logind.conf.d/agri-hub.conf")
    assert "HandleLidSwitch=ignore" in logind and "HandleLidSwitchExternalPower=ignore" in logind
    assert "systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target" in lab.events()


@needs_bash
def test_firewall_role_is_applied(lab):
    apply(lab, "--psk-file", psk_file(lab))
    calls = "\n".join(lab.events())
    assert "ufw allow in on eth0 to any port 22 proto tcp" in calls
    assert "ufw route deny in on wlan0 out on eth0" in calls
    assert "ufw allow in on wg0 from 10.20.0.10 to any port 9100 proto tcp" in calls
    assert "--ctorigsrc 10.20.0.10/32 -j DROP" in (lab.tmp / "after.rules").read_text(encoding="utf-8")


@needs_bash
def test_no_nat_is_ever_added(lab):
    apply(lab, "--psk-file", psk_file(lab))
    text = "\n".join(lab.events()) + (lab.tmp / "after.rules").read_text(encoding="utf-8")
    assert "MASQUERADE" not in text and "SNAT" not in text and "ip_forward" not in text


@needs_bash
def test_docker_is_ordered_after_the_addresses(lab):
    apply(lab, "--psk-file", psk_file(lab))
    drop_in = written(lab, "etc/systemd/system/docker.service.d/agri-hub.conf")
    assert "wg-quick@wg0.service" in drop_in and "systemd-networkd.service" in drop_in


@needs_bash
def test_second_run_rewrites_and_restarts_nothing(lab):
    first = apply(lab, "--psk-file", psk_file(lab))
    assert first.rc == 0, first.err
    (lab.tmp / "events.log").unlink()
    second = apply(lab, "--psk-file", psk_file(lab))
    assert second.rc == 0, second.err
    assert "writing:" not in second.out
    events = lab.events()
    assert not [event for event in events if " restart " in event]
    assert "unchanged" in second.out


@needs_bash
def test_second_run_keeps_the_password_without_the_file(lab):
    apply(lab, "--psk-file", psk_file(lab))
    second = apply(lab)
    assert second.rc == 0, second.err
    assert f"wpa_passphrase={PSK}" in written(lab, "etc/hostapd/hostapd.conf")
    assert "writing: /etc/hostapd" not in second.out


@needs_bash
def test_manual_wireguard_step_is_named(lab):
    result = apply(lab, "--psk-file", psk_file(lab))
    assert "MANUAL: /etc/wireguard/wg0.conf" in result.out
    assert not [event for event in lab.events() if "wg-quick" in event]
    (lab.tmp / "root" / "etc" / "wireguard").mkdir(parents=True)
    (lab.tmp / "root" / "etc" / "wireguard" / "wg0.conf").write_text("x", encoding="utf-8")
    apply(lab, "--psk-file", psk_file(lab))
    assert "systemctl enable --now wg-quick@wg0" in lab.events()


def test_templates_hold_no_password_and_no_comment():
    for path in TEMPLATES.iterdir():
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(^|\s)#", text), path
        assert not re.search(r"wpa_passphrase=(?!@PSK@)", text), path


def test_readme_states_the_access_point_choice():
    text = (FIELD / "README.md").read_text(encoding="utf-8")
    assert "hostapd" in text and "dnsmasq" in text and "NetworkManager" in text


def test_field_addresses_match_the_firmware():
    text = (REPO / "firmware" / "lib" / "agri_core" / "src" / "node_config.h").read_text(encoding="utf-8")
    assert "raw/agri" in text


@needs_bash
def test_hub_time_comes_from_monitoring_and_serves_the_field_network(lab):
    result = lab.run("prepare-hub.sh", *ARGS, "--dry-run")
    assert result.rc == 0, result.err
    assert "server 10.20.0.10 iburst" in result.out
    assert "allow 192.168.50.0/24" in result.out
    assert "local stratum 10 orphan" in result.out
    assert "pool ntp.ubuntu.com" not in result.out


SUDO_RULE = ("agri ALL=(root) NOPASSWD: /usr/sbin/iw dev wlan0 set txpower fixed *, /usr/sbin/iw dev wlan0 set txpower auto, "
             "/usr/sbin/iw dev wlan0 station dump")


@needs_bash
def test_orchestrator_sudo_rule_covers_only_the_wifi_power_and_station_list(lab):
    lab.tool("visudo", LOGGER)
    result = apply(lab, "--psk-file", psk_file(lab), "--orchestrator-user", "agri")
    assert result.rc == 0, result.err
    assert written(lab, "etc/sudoers.d/agri-field-iw").splitlines() == [SUDO_RULE]
    checks = [event for event in lab.events() if event.startswith("visudo")]
    assert len(checks) == 1 and checks[0].startswith("visudo -c -q -f ")
    again = apply(lab, "--psk-file", psk_file(lab), "--orchestrator-user", "agri")
    assert "unchanged: /etc/sudoers.d/agri-field-iw" in again.out


@needs_bash
def test_a_refused_sudo_rule_is_not_installed(lab):
    lab.tool("visudo", "#!/usr/bin/env bash\nexit 1\n")
    result = apply(lab, "--psk-file", psk_file(lab), "--orchestrator-user", "agri")
    assert result.rc != 0
    assert not (lab.tmp / "root" / "etc/sudoers.d/agri-field-iw").exists()


@needs_bash
def test_no_orchestrator_user_writes_no_sudo_rule(lab):
    result = apply(lab, "--psk-file", psk_file(lab))
    assert result.rc == 0, result.err
    assert "no --orchestrator-user" in result.out
    assert not (lab.tmp / "root" / "etc/sudoers.d").exists()


@needs_bash
def test_dry_run_shows_the_sudo_rule(lab):
    result = lab.run("prepare-hub.sh", *ARGS, "--skip-base", "--dry-run", "--orchestrator-user", "agri")
    assert result.rc == 0, result.err
    assert f"rule: {SUDO_RULE}" in result.out
    assert "[dry-run] visudo -c -q -f" in result.out
    assert "11/11 sudo for the orchestrator" in result.out


@needs_bash
def test_bad_orchestrator_user_is_refused(lab):
    assert lab.run("prepare-hub.sh", *ARGS, "--dry-run", "--orchestrator-user", "Agri;rm").rc == 2


def write_ssid(lab, value):
    text = lab.hub_env.read_text(encoding="utf-8").replace("FIELD_SSID=test field ssid\n", "" if value is None else f"FIELD_SSID={value}\n")
    lab.hub_env.write_text(text, encoding="utf-8", newline="\n")


@needs_bash
@pytest.mark.parametrize("value", [None, ""])
def test_hostapd_needs_the_ssid_from_the_hub_env(lab, value):
    write_ssid(lab, value)
    result = apply(lab, "--psk-file", psk_file(lab))
    assert result.rc == 2
    assert "FIELD_SSID is empty" in result.err and "WIFI_SSID in firmware/include/secrets.h" in result.err
    assert not (lab.tmp / "root" / "etc" / "hostapd").exists()


@needs_bash
def test_dry_run_without_the_ssid_shows_a_placeholder(lab):
    write_ssid(lab, None)
    result = lab.run("prepare-hub.sh", *ARGS, "--skip-base", "--dry-run")
    assert result.rc == 0, result.err
    assert "the dry run shows <FIELD_SSID>; a real run stops here" in result.err
    assert "6/11 Access point <FIELD_SSID>, WPA2" in result.out


@needs_bash
@pytest.mark.parametrize("value", ["x" * 33, "bad|ssid", "a&b", "quote\"d"])
def test_bad_ssid_is_refused(lab, value):
    write_ssid(lab, value)
    assert apply(lab, "--psk-file", psk_file(lab)).rc == 2


def test_no_ssid_is_written_in_the_repository():
    assert "ssid=@SSID@" in (TEMPLATES / "hostapd.conf.tmpl").read_text(encoding="utf-8").splitlines()
    example = (REPO / "infra" / "compose" / "hub" / ".env.example").read_text(encoding="utf-8").splitlines()
    assert "FIELD_SSID=" in example
