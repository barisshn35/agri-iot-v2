import csv
import io
import re
import stat
import subprocess
import sys

import pytest

from conftest import BASH, FIELD, LOGGER, REPO, needs_bash, posix

pytestmark = needs_bash
LAN = ("--field-ap", "mikrotik", "--field-if", "enp3s0", "--skip-base")
NODES = ("--node", "n1=192.168.50.10", "--node", "n2=192.168.50.11")
FAKE_TIMEOUT = r"""#!/usr/bin/env bash
printf '%s\n' "timeout $*" >> "$FAKE_DIR/events.log"
while [[ ${1:-} == -* ]]; do
  if [[ $1 == -k ]]; then shift 2; else shift; fi
done
shift
if [[ " $* " == *" cloud-check "* ]]; then
  exit "$(cat "$FAKE_DIR/cloud_tcp_rc" 2>/dev/null || echo 1)"
fi
exec "$@"
"""
FAKE_CONNTRACK = LOGGER + r"""
address=""
while [ $# -gt 0 ]; do
  if [ "$1" = -s ]; then address=$2; shift 2; else shift; fi
done
grep -F "src=$address " "$FAKE_DIR/conntrack.txt" 2>/dev/null || true
"""


def lan_tools(lab):
    for name in ("getent", "groupadd", "usermod", "udevadm", "update-grub", "netplan", "sysctl", "visudo"):
        lab.tool(name, LOGGER)
    lab.tool("timeout", FAKE_TIMEOUT)
    lab.tool("conntrack", FAKE_CONNTRACK)
    after = lab.tmp / "after.rules"
    if not after.exists():
        after.write_text("*filter\nCOMMIT\n", encoding="utf-8", newline="\n")


def prepare(lab, *extra, env=None):
    lan_tools(lab)
    return lab.run("prepare-hub.sh", *LAN, *extra, env=env)


def written(lab, relative):
    return (lab.tmp / "root" / relative).read_text(encoding="utf-8")


@pytest.mark.parametrize("args", [
    ["--field-ap", "openwrt", "--field-if", "eth0"],
    ["--field-ap", "mikrotik"],
    ["--field-ap", "mikrotik", "--field-if", "bad if"],
    ["--field-ap", "mikrotik", "--field-if", "eth0", "--wifi-if", "wlan0"],
    ["--field-ap", "mikrotik", "--field-if", "eth0", "--n1-mac", "aa:bb:cc:dd:ee:01"],
    ["--field-ap", "mikrotik", "--field-if", "eth0", "--campaign-mode", "maybe"],
    ["--wifi-if", "wlan0", "--uplink-if", "eth0", "--apply-network"],
])
def test_lan_arguments_are_checked(lab, args):
    assert lab.run("prepare-hub.sh", *args, "--dry-run").rc == 2


def test_lan_dry_run_changes_nothing(lab):
    lan_tools(lab)
    result = lab.run("prepare-hub.sh", *LAN, "--dry-run", "--campaign-mode", "on")
    assert result.rc == 0, result.err
    assert not (lab.tmp / "root").exists()
    assert "dry-run: nothing was changed" in result.out
    assert "hostapd" not in [line.split()[-1] for line in result.out.splitlines() if "install" in line]
    for step in ("1/11", "5/11 Static address 192.168.50.1/24 on enp3s0, gateway 192.168.50.254, IPv6 off", "7/11 Firewall: one NIC", "10/11 sudo for the orchestrator", "11/11 Campaign mode"):
        assert step in result.out


def test_lan_installs_no_access_point_packages(lab):
    lab.tool("dpkg", '#!/usr/bin/env bash\nexit 1\n')
    result = prepare(lab)
    assert result.rc == 0, result.err
    installs = [event for event in lab.events() if event.startswith("apt-get") and " install " in event]
    assert installs == ["apt-get install -y -q nftables mosquitto-clients wireguard-tools conntrack openssh-client"]
    assert not [event for event in lab.events() if "hostapd.conf" in event or "dnsmasq.d" in event]
    assert not (lab.tmp / "root" / "etc" / "hostapd").exists() and not (lab.tmp / "root" / "etc" / "dnsmasq.d").exists()


def test_lan_turns_off_an_old_access_point(lab):
    result = prepare(lab)
    assert result.rc == 0, result.err
    assert "systemctl disable --now hostapd" in lab.events() and "systemctl disable --now dnsmasq" in lab.events()


def test_lan_static_address_without_dhcp_and_without_ipv6(lab):
    result = prepare(lab)
    assert result.rc == 0, result.err
    netplan = written(lab, "etc/netplan/60-agri-field.yaml")
    for line in ("    enp3s0:", "      dhcp4: false", "      accept-ra: false", "      link-local: []", "      addresses: [192.168.50.1/24]", "          via: 192.168.50.254"):
        assert line in netplan.splitlines()
    sysctl = written(lab, "etc/sysctl.d/60-agri-field.conf").splitlines()
    assert "net.ipv6.conf.enp3s0.disable_ipv6 = 1" in sysctl and "net.ipv6.conf.enp3s0.accept_ra = 0" in sysctl
    assert "net.ipv4.conf.enp3s0.send_redirects = 0" in sysctl and "net.ipv4.conf.all.send_redirects = 0" in sysctl
    assert "network: {config: disabled}" in written(lab, "etc/cloud/cloud.cfg.d/99-agri-disable-network-config.cfg")
    assert "netplan apply" not in lab.events()
    assert "MANUAL: run 'sudo netplan apply' on the console" in result.out


def test_apply_network_applies_netplan(lab):
    result = prepare(lab, "--apply-network")
    assert result.rc == 0, result.err
    assert "netplan apply" in lab.events()


def test_lan_sleep_console_and_avahi(lab):
    result = prepare(lab)
    assert result.rc == 0, result.err
    assert "HandleLidSwitch=ignore" in written(lab, "etc/systemd/logind.conf.d/agri-hub.conf")
    assert "consoleblank=60" in written(lab, "etc/default/grub.d/agri-console.cfg")
    events = lab.events()
    assert "systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target" in events
    assert [event for event in events if event.startswith("update-grub")]
    assert "systemctl disable --now avahi-daemon.service avahi-daemon.socket" in events
    assert "systemctl mask avahi-daemon.service avahi-daemon.socket" in events


def test_lan_firewall_and_docker_order(lab):
    result = prepare(lab)
    assert result.rc == 0, result.err
    calls = "\n".join(lab.events())
    assert "ufw default deny incoming" in calls and "ufw default deny routed" in calls
    assert "ufw allow in on enp3s0 from 192.168.50.0/24 to any port 1883 proto tcp" in calls
    assert "ufw allow in on enp3s0 from 192.168.50.0/24 to any port 22 proto tcp" in calls
    assert "ufw route allow in on br-agri-hub out on enp3s0 to 203.0.113.10 port 8883 proto tcp" in calls
    assert "port 67" not in calls and "route deny" not in calls
    rules = (lab.tmp / "after.rules").read_text(encoding="utf-8")
    assert "-A DOCKER-USER -p tcp -m multiport --dports 1883,8883 -m conntrack --ctstate DNAT ! -i enp3s0 -j DROP" in rules
    assert "-A DOCKER-USER -p tcp --dport 1884 -m conntrack --ctstate DNAT ! -i wg0 -j DROP" in rules
    drop_in = written(lab, "etc/systemd/system/docker.service.d/agri-hub.conf")
    assert "network-online.target" in drop_in and "wg-quick@wg0.service" in drop_in and "hostapd" not in drop_in


@pytest.mark.skipif(sys.platform == "win32", reason="the powercap zone name has a colon, which Windows paths refuse")
def test_rapl_permission_is_narrow(lab):
    zone = lab.tmp / "root" / "sys" / "class" / "powercap" / "intel-rapl:0"
    zone.mkdir(parents=True)
    (zone / "energy_uj").write_text("1\n", encoding="utf-8")
    result = prepare(lab, "--orchestrator-user", "agri")
    assert result.rc == 0, result.err
    rule = written(lab, "etc/udev/rules.d/60-agri-rapl.rules")
    assert 'KERNEL=="intel-rapl:*"' in rule and "chgrp agri-power /sys%p/energy_uj" in rule and "chmod 0440 /sys%p/energy_uj" in rule
    assert "o+r" not in rule and "0444" not in rule
    events = lab.events()
    assert "usermod -aG agri-power agri" in events
    assert "udevadm trigger --subsystem-match=powercap --action=add" in events


def test_no_rapl_skips_the_rule(lab):
    result = prepare(lab)
    assert result.rc == 0, result.err
    assert "no /sys/class/powercap/intel-rapl:* on this machine" in result.out
    assert not (lab.tmp / "root" / "etc" / "udev").exists()


def test_campaign_mode_on_and_off(lab):
    result = prepare(lab, "--campaign-mode", "on")
    assert result.rc == 0, result.err
    assert 'Unattended-Upgrade::Automatic-Reboot "false";' in written(lab, "etc/apt/apt.conf.d/52agri-campaign")
    assert "$nrconf{restart} = 'l';" in written(lab, "etc/needrestart/conf.d/agri-campaign.conf")
    assert "systemctl mask apt-daily-upgrade.timer" in lab.events()
    off = prepare(lab, "--campaign-mode", "off")
    assert off.rc == 0, off.err
    assert not (lab.tmp / "root" / "etc/apt/apt.conf.d/52agri-campaign").exists()
    assert not (lab.tmp / "root" / "etc/needrestart/conf.d/agri-campaign.conf").exists()
    assert "systemctl unmask apt-daily-upgrade.timer" in lab.events()


def test_campaign_mode_works_with_hostapd_too(lab):
    lan_tools(lab)
    path = lab.tmp / "psk.txt"
    path.write_text("field-wifi-pass-123\n", encoding="utf-8", newline="\n")
    result = lab.run("prepare-hub.sh", "--wifi-if", "wlan0", "--uplink-if", "eth0", "--skip-base", "--psk-file", posix(path), "--campaign-mode", "on")
    assert result.rc == 0, result.err
    assert "==> Campaign mode" in result.out
    assert (lab.tmp / "root" / "etc/apt/apt.conf.d/52agri-campaign").exists()


def test_lan_second_run_rewrites_nothing(lab):
    first = prepare(lab)
    assert first.rc == 0, first.err
    (lab.tmp / "events.log").unlink()
    second = prepare(lab)
    assert second.rc == 0, second.err
    assert "writing:" not in second.out
    assert "netplan unchanged, nothing to apply" in second.out


def test_lan_refuses_node_addresses_inside_the_pool(lab, tmp_path):
    import yaml
    raw = yaml.safe_load((REPO / "infra" / "inventory.yml").read_text(encoding="utf-8"))
    raw["field_hub"]["nodes"][0]["ip"] = "192.168.50.120"
    path = tmp_path / "inventory.yml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    lan_tools(lab)
    result = lab.run("prepare-hub.sh", *LAN, "--dry-run", "--inventory", posix(path))
    assert result.rc == 2
    assert "inside the DHCP pool" in result.err


def counters(lab):
    lab.set_counters(cloud_tx=(11, 2200), cloud_rx=(9, 900), mgmt_tx=(100, 12000), mgmt_rx=(50, 3000), node_tx=(30, 31000), node_rx=(40, 47000))


def test_wan_counter_counts_both_directions_of_the_nodes(lab):
    counters(lab)
    start = lab.run("wan-counter.sh", "start", "r1", *NODES)
    assert start.rc == 0, start.err
    rules = lab.rules()
    assert "set field_nodes { type ipv4_addr; elements = { 192.168.50.10, 192.168.50.11 } }" in rules
    assert rules.count("ip daddr @field_nodes counter name node_tx") == 2
    assert rules.count("ip saddr @field_nodes counter name node_rx") == 2
    stop = lab.run("wan-counter.sh", "stop", "r1")
    assert stop.rc == 0, stop.err
    row = list(csv.DictReader(io.StringIO((lab.data / "wan-counter" / "r1.csv").read_text(encoding="utf-8"))))[0]
    assert (row["node_tx_bytes"], row["node_rx_bytes"], row["node_tx_packets"], row["node_rx_packets"]) == ("31000", "47000", "30", "40")
    assert row["cloud_tx_bytes"] == "2200"


def test_wan_counter_without_nodes_keeps_the_old_row(lab):
    counters(lab)
    assert lab.run("wan-counter.sh", "start", "r2").rc == 0
    assert "field_nodes" not in lab.rules()
    stop = lab.run("wan-counter.sh", "stop", "r2")
    assert stop.out.splitlines()[0].endswith("messages,mgmt_bytes")


@pytest.mark.parametrize("value", ["n1", "n1=999.1.1.1", "x=192.168.50.10", "n1=192.168.50.10;rm"])
def test_wan_counter_node_values_are_checked(lab, value):
    assert lab.run("wan-counter.sh", "start", "r1", "--node", value, "--dry-run").rc == 2


FAKE_WG = LOGGER + r"""
case "${2:-} ${3:-}" in
  "wg0 endpoints") cat "$FAKE_DIR/wg-endpoint.txt" 2>/dev/null ;;
  "wg0 latest-handshakes")
    age=$(cat "$FAKE_DIR/wg-age.txt" 2>/dev/null || echo 20)
    printf 'peerkey=\t%s\n' "$(( $(date +%s) - age ))" ;;
esac
"""


def wireguard(lab, endpoint="203.0.113.10:51820", age=20):
    lab.tool("wg", FAKE_WG)
    (lab.tmp / "wg-endpoint.txt").write_text(f"peerkey=\t{endpoint}\n" if endpoint else "", encoding="utf-8")
    (lab.tmp / "wg-age.txt").write_text(f"{age}\n", encoding="utf-8")


def chain(rules, name):
    return rules.split(f"chain {name} {{", 1)[1].split("\n  }", 1)[0]


def test_block_all_keeps_wireguard_when_the_endpoint_is_the_cloud(lab):
    lan_tools(lab)
    wireguard(lab)
    (lab.tmp / "conntrack.txt").write_text("tcp 6 431999 ESTABLISHED src=192.168.50.10 dst=192.168.50.1 sport=5000 dport=8883 \ntcp 6 431999 ESTABLISHED src=192.168.50.11 dst=192.168.50.1 sport=5001 dport=1883 \n", encoding="utf-8")
    result = lab.run("fault.sh", "wan", "30", "--block-all", "--verify", *NODES)
    assert result.rc == 0, result.err
    rules = lab.rules()
    output, inbound, forward = chain(rules, "output"), chain(rules, "input"), chain(rules, "forward")
    assert output.index("ip daddr 203.0.113.10 udp dport 51820 accept") < output.index("ip daddr 203.0.113.10 meta l4proto { tcp, icmp } drop")
    assert inbound.index("ip saddr 203.0.113.10 udp sport 51820 accept") < inbound.index("ip saddr 203.0.113.10 meta l4proto { tcp, icmp } drop")
    assert "ip daddr 203.0.113.10 udp dport 51820 accept" in forward
    assert "ip daddr 203.0.113.10 drop" not in rules and "ip saddr 203.0.113.10 drop" not in rules
    assert "udp" not in rules.replace("udp dport 51820 accept", "").replace("udp sport 51820 accept", "")
    assert "its UDP stays open, only TCP and ICMP to the Cloud are dropped" in result.err
    lines = [line for line in result.out.splitlines() if line.startswith("verify")]
    assert lines == ["verify moment=down cloud_tcp=blocked nodes=n1,n2 wg=up", "verify moment=mid cloud_tcp=blocked nodes=n1,n2 wg=up",
                     "verify moment=up cloud_tcp=blocked nodes=n1,n2 wg=up"]


def test_block_all_with_another_endpoint_drops_tcp_and_icmp_only(lab):
    lan_tools(lab)
    wireguard(lab, endpoint="198.51.100.7:51820")
    assert lab.run("fault.sh", "wan", "30", "--block-all", "--verify", *NODES).rc == 0
    rules = lab.rules()
    assert "accept" not in rules.split("policy accept;", 1)[1].replace("policy accept;", "")
    assert "ip daddr 203.0.113.10 meta l4proto { tcp, icmp } drop" in rules


def test_endpoint_comes_from_wg0_conf_when_wg_show_is_empty(lab):
    lan_tools(lab)
    wireguard(lab, endpoint="")
    conf = lab.tmp / "wg0.conf"
    conf.write_text("[Interface]\nAddress = 10.30.0.2/32\n\n[Peer]\nEndpoint = 203.0.113.10:51820\n", encoding="utf-8", newline="\n")
    result = lab.run("fault.sh", "wan", "30", "--block-all", env={"FAULT_WG_CONF": posix(conf)})
    assert result.rc == 0, result.err
    assert "ip daddr 203.0.113.10 udp dport 51820 accept" in lab.rules()


def test_an_old_handshake_shows_wireguard_down(lab):
    lan_tools(lab)
    wireguard(lab, age=400)
    result = lab.run("fault.sh", "wan", "30", "--block-all", "--verify", *NODES)
    assert [line.rsplit(" ", 1)[1] for line in result.out.splitlines() if line.startswith("verify")] == ["wg=down"] * 3


def test_verify_sees_the_cloud_open_after_the_fault(lab):
    lan_tools(lab)
    wireguard(lab)
    (lab.tmp / "conntrack.txt").write_text("tcp 6 1 ESTABLISHED src=192.168.50.10 dst=192.168.50.1 sport=5000 dport=1883 \n", encoding="utf-8")
    lab.tool("nft", (lab.bin / "nft").read_text(encoding="utf-8").replace('case "${1:-} ${2:-}" in', 'if [[ ${1:-} == delete ]]; then echo 0 > "$FAKE_DIR/cloud_tcp_rc"; fi\ncase "${1:-} ${2:-}" in'))
    result = lab.run("fault.sh", "wan", "30", "--block-all", "--verify", *NODES)
    assert result.rc == 0, result.err
    lines = [line for line in result.out.splitlines() if line.startswith("verify")]
    assert lines == ["verify moment=down cloud_tcp=blocked nodes=n1 wg=up", "verify moment=mid cloud_tcp=blocked nodes=n1 wg=up", "verify moment=up cloud_tcp=open nodes=n1 wg=up"]


def test_stop_signals_the_active_fault(lab):
    lan_tools(lab)
    (lab.tmp / "run").mkdir()
    (lab.tmp / "run" / "fault").write_text("pid=999999\nfault=wan\n", encoding="utf-8")
    result = lab.run("fault.sh", "stop")
    assert result.rc == 0, result.err
    assert "fault.sh pid 999999 is not running" in result.out
    (lab.tmp / "run" / "fault").unlink()
    assert lab.run("fault.sh", "stop").out.strip() == "no active fault"
    assert lab.run("fault.sh", "stop", "30").rc == 2


@pytest.mark.parametrize("args", [["hub", "30", "--verify", *NODES], ["wan", "30", "--verify"], ["node", "30", "--block-all"], ["wan", "30", "--node", "n1=nope"]])
def test_verify_arguments_are_checked(lab, args):
    assert lab.run("fault.sh", *args, "--dry-run").rc == 2


def test_default_wan_fault_is_unchanged(lab):
    result = lab.run("fault.sh", "wan", "30", "--dry-run")
    assert result.rc == 0, result.err
    assert "ip daddr 203.0.113.10 tcp dport 8883 drop" in result.out
    assert "verify" not in result.out


def mikrotik_conf(lab, **changes):
    key = lab.tmp / "key"
    key.write_text("k\n", encoding="utf-8")
    known = lab.tmp / "known"
    known.write_text("h\n", encoding="utf-8")
    values = {"MIKROTIK_HOST": "192.168.50.254", "MIKROTIK_PORT": "22", "MIKROTIK_USER": "agri-hub", "MIKROTIK_KEY": posix(key), "MIKROTIK_KNOWN_HOSTS": posix(known), "MIKROTIK_WLAN": "wlan1"}
    values.update(changes)
    conf = lab.tmp / "mikrotik.conf"
    conf.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8", newline="\n")
    return {"MIKROTIK_CONF": posix(conf)}


def fake_ssh(lab, body):
    lab.tool("ssh", LOGGER + body)
    lan_tools(lab)


def test_mikrotik_dry_run_prints_the_routeros_command(lab):
    env = mikrotik_conf(lab)
    result = lab.run("ap-mikrotik.sh", "txpower-set", "5", "--dry-run", env=env)
    assert result.rc == 0, result.err
    assert result.out.strip() == "would run on agri-hub@192.168.50.254:22: /interface wireless set [find name=wlan1] tx-power-mode=all-rates-fixed tx-power=5"
    default = lab.run("ap-mikrotik.sh", "txpower-default", "--dry-run", env=env)
    assert "tx-power-mode=default" in default.out
    stations = lab.run("ap-mikrotik.sh", "stations", "--dry-run", env=env)
    assert "/interface wireless registration-table print terse without-paging where interface=wlan1" in stations.out


@pytest.mark.parametrize("args", [[], ["moon"], ["txpower-set"], ["txpower-set", "0"], ["txpower-set", "31"], ["txpower-set", "5;reboot"], ["ready", "x"]])
def test_mikrotik_arguments_are_checked(lab, args):
    assert lab.run("ap-mikrotik.sh", *args, "--dry-run", env=mikrotik_conf(lab)).rc == 2


@pytest.mark.parametrize("change", [{"MIKROTIK_HOST": "router.local"}, {"MIKROTIK_USER": "a b"}, {"MIKROTIK_WLAN": "wlan1;x"}, {"MIKROTIK_PORT": "ssh"}])
def test_mikrotik_configuration_is_checked(lab, change):
    assert lab.run("ap-mikrotik.sh", "ready", "--dry-run", env=mikrotik_conf(lab, **change)).rc == 2


def test_missing_configuration_names_the_example(lab):
    result = lab.run("ap-mikrotik.sh", "ready", env={"MIKROTIK_CONF": posix(lab.tmp / "none.conf")})
    assert result.rc == 2 and "mikrotik.conf.example" in result.err


def test_mikrotik_answers_are_passed_through(lab):
    fake_ssh(lab, 'printf "identity=agri-ap\\r\\nwlan_running=true\\r\\n"\n')
    result = lab.run("ap-mikrotik.sh", "ready", env=mikrotik_conf(lab))
    assert result.rc == 0, result.err
    assert result.out.splitlines() == ["identity=agri-ap", "wlan_running=true"]
    call = next(event for event in lab.events() if event.startswith("ssh "))
    assert "-o BatchMode=yes" in call and "-o StrictHostKeyChecking=yes" in call and "agri-hub@192.168.50.254" in call


@pytest.mark.parametrize("rc", [255, 124])
def test_unreachable_mikrotik_exits_three(lab, rc):
    fake_ssh(lab, f"exit {rc}\n")
    result = lab.run("ap-mikrotik.sh", "stations", env=mikrotik_conf(lab))
    assert result.rc == 3
    assert "no answer from the MikroTik" in result.err


def test_routeros_error_exits_one(lab):
    fake_ssh(lab, 'echo "failure: not enough permissions"\n')
    result = lab.run("ap-mikrotik.sh", "txpower-default", env=mikrotik_conf(lab))
    assert result.rc == 1
    assert "RouterOS refused 'txpower-default'" in result.err


def render(tmp_path, *extra, env_text=None, out=None):
    secrets = {"ssid": "agri-field", "psk": "field-wifi-pass-123", "user": "hub-user-password-1"}
    paths = {}
    for name, value in secrets.items():
        paths[name] = tmp_path / f"{name}.txt"
        paths[name].write_text(value + "\n", encoding="utf-8")
    env = tmp_path / "env-field.yml"
    env.write_text(env_text or (REPO / "experiments" / "env-field-mikrotik.example.yml").read_text(encoding="utf-8").replace("../infra/inventory.yml", (REPO / "infra" / "inventory.yml").as_posix()), encoding="utf-8")
    target = out or tmp_path / "agri-field.rsc"
    done = subprocess.run([sys.executable, str(FIELD / "mikrotik" / "render_rsc.py"), "--env", str(env), "--ssid-file", str(paths["ssid"]), "--psk-file", str(paths["psk"]),
                           "--user-password-file", str(paths["user"]), "--out", str(target), *extra], capture_output=True, text=True)
    return done, target


def test_rsc_takes_the_nodes_from_the_environment_file(tmp_path):
    done, target = render(tmp_path, "--channel", "11")
    assert done.returncode == 0, done.stderr
    text = target.read_text(encoding="utf-8")
    assert "/ip dhcp-server lease add server=agri-dhcp mac-address=AA:BB:CC:00:00:01 address=192.168.50.10 comment=n1" in text
    assert "/ip dhcp-server lease add server=agri-dhcp mac-address=AA:BB:CC:00:00:02 address=192.168.50.11 comment=n2" in text
    assert "frequency=2462" in text and "channel-width=20mhz" in text and "wps-mode=disabled" in text
    assert "ranges=192.168.50.100-192.168.50.150" in text and "ntp-server=192.168.50.1" in text
    assert "/system ntp client set enabled=yes servers=192.168.50.1" in text
    assert 'ssid="agri-field"' in text and 'wpa2-pre-shared-key="field-wifi-pass-123"' in text
    assert not re.search(r"@[A-Z0-9_]+@", text)


def test_rsc_refuses_a_target_in_the_repository(tmp_path):
    done, target = render(tmp_path, out=FIELD / "mikrotik" / "agri-field.rsc")
    assert done.returncode == 2 and "inside the repository" in done.stderr
    assert not target.exists()


def test_rsc_refuses_reservations_inside_the_pool(tmp_path):
    text = (REPO / "experiments" / "env-field-mikrotik.example.yml").read_text(encoding="utf-8").replace("../infra/inventory.yml", (REPO / "infra" / "inventory.yml").as_posix())
    done, target = render(tmp_path, env_text=text.replace("n1: 192.168.50.10", "n1: 192.168.50.120"))
    assert done.returncode == 2 and "inside the DHCP pool" in done.stderr


def test_rsc_example_has_placeholders_and_the_hardening():
    text = (FIELD / "mikrotik" / "agri-field.rsc.example").read_text(encoding="utf-8")
    for placeholder in ("@SSID@", "@PSK@", "@N1_MAC@", "@N2_MAC@", "@HUB_USER_PASSWORD@"):
        assert placeholder in text
    for line in ("/ip service set telnet disabled=yes", "/ip service set ftp disabled=yes", "/ip service set www disabled=yes", "/ip service set api disabled=yes",
                 "/ip service set ssh address=@NETWORK@ disabled=no", "/ip service set winbox address=@NETWORK@ disabled=no", "/user group add name=agri-hub-ro policy=ssh,read",
                 "/user add name=agri-hub group=agri-hub-ro address=@HUB_IP@/32 password=\"@HUB_USER_PASSWORD@\" disabled=no"):
        assert line in text.splitlines()
    assert "action=drop in-interface-list=LAN out-interface-list=WAN" in text
    assert "aes-ccm" in text and "tkip" not in text and "wpa-psk" not in text.replace("wpa2-psk", "")
    assert "#" not in text


def test_new_scripts_are_lf_and_strict():
    for name in ("ap-mikrotik.sh", "lib/prepare-lan.sh", "lib/campaign-mode.sh", "lib/rapl.sh"):
        data = (FIELD / name).read_bytes()
        assert b"\r\n" not in data
    assert b"set -euo pipefail" in (FIELD / "ap-mikrotik.sh").read_bytes()


def test_orchestrator_user_gets_sudo_for_the_three_field_scripts_only(lab):
    result = prepare(lab, "--orchestrator-user", "orch")
    assert result.rc == 0, result.err
    rule = written(lab, "etc/sudoers.d/agri-field").splitlines()
    field_dir = posix(FIELD)
    assert rule == [f"orch ALL=(root) NOPASSWD: {field_dir}/fault.sh, {field_dir}/wan-counter.sh, {field_dir}/cpu-governor.sh"]
    assert "pkill" not in rule[0] and "iw" not in rule[0].replace("/", " ").split()
    assert any(event.startswith("visudo -c -q -f ") for event in lab.events())
    again = prepare(lab, "--orchestrator-user", "orch")
    assert "unchanged: /etc/sudoers.d/agri-field" in again.out


def test_a_refused_field_sudo_rule_is_not_installed(lab):
    lan_tools(lab)
    lab.tool("visudo", "#!/usr/bin/env bash\nexit 1\n")
    result = lab.run("prepare-hub.sh", *LAN, "--orchestrator-user", "orch")
    assert result.rc != 0
    assert not (lab.tmp / "root" / "etc/sudoers.d/agri-field").exists()


def test_without_orchestrator_user_no_field_sudo_rule(lab):
    result = prepare(lab)
    assert result.rc == 0, result.err
    assert "no --orchestrator-user, /etc/sudoers.d/agri-field not written" in result.out
