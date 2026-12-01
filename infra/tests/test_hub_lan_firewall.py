import re

import pytest

from conftest import INFRA, fake_tool, needs_bash, path_env, posix, run_script

FIREWALL = INFRA / "firewall-role.sh"
FIELD = "192.168.50.0/24"
MONITORING = "10.20.0.10"
HUB = "10.30.0.2"
LAN = ("hub", "--field-ap", "mikrotik", "--field-if", "enp3s0", "--cloud-address", "203.0.113.10")


def lan_dry(*args):
    result = run_script(FIREWALL, *LAN, "--dry-run", *args)
    assert result.returncode == 0, result.stderr
    return result.stdout


def docker_rules(output):
    return [line.strip() for line in output.splitlines() if line.strip().startswith("-A DOCKER-USER")]


@needs_bash
def test_one_nic_inbound_is_closed_except_the_field_services_and_the_tunnel():
    output = lan_dry()
    allows = re.findall(r"ufw allow (.*)", output)
    assert allows[:4] == [
        f"in on enp3s0 from {FIELD} to any port 1883 proto tcp comment mosquitto from the field network",
        f"in on enp3s0 from {FIELD} to any port 8883 proto tcp comment mosquitto tls from the field network",
        f"in on enp3s0 from {FIELD} to any port 123 proto udp comment chrony for the field network",
        f"in on enp3s0 from {FIELD} to any port 22 proto tcp comment ssh from the field network",
    ]
    assert all(rule.startswith(f"in on wg0 from {MONITORING} ") for rule in allows[4:])
    assert "ufw default deny incoming" in output and "ufw default allow outgoing" in output and "ufw default deny routed" in output
    assert len(re.findall(r"port 22 proto tcp", output)) == 2
    assert "port 67" not in output and "route deny" not in output and "MASQUERADE" not in output


@needs_bash
def test_the_gateway_container_reaches_only_the_cloud_broker():
    output = lan_dry()
    routes = re.findall(r"ufw route allow (.*)", output)
    assert routes == ["in on br-agri-hub out on enp3s0 to 203.0.113.10 port 8883 proto tcp comment hub gateway to the cloud broker"]


@needs_bash
def test_broker_rules_hold_whatever_the_address():
    rules = docker_rules(lan_dry())
    assert rules[:3] == [
        "-A DOCKER-USER -p tcp -m multiport --dports 1883,8883 -m conntrack --ctstate DNAT ! -i enp3s0 -j DROP",
        f"-A DOCKER-USER -p tcp -m multiport --dports 1883,8883 -m conntrack --ctstate DNAT ! -s {FIELD} -j DROP",
        "-A DOCKER-USER -p tcp --dport 1884 -m conntrack --ctstate DNAT ! -i wg0 -j DROP",
    ]
    assert not [rule for rule in rules[:3] if "--ctorigdst" in rule]
    assert rules[-2:] == ["-A DOCKER-USER -i enp3s0 -p tcp -m conntrack --ctstate DNAT -m multiport ! --dports 1883,8883 -j DROP", "-A DOCKER-USER -j RETURN"]


@needs_bash
def test_monitoring_ports_stay_on_the_tunnel():
    rules = docker_rules(lan_dry())
    for port in (1883, 9108, 9110, 9111, 9112, 9234):
        assert f"-A DOCKER-USER ! -i wg0 -p tcp -m conntrack --ctorigdst {HUB} --ctorigdstport {port} --ctdir ORIGINAL -j DROP" in rules
        assert f"-A DOCKER-USER -p tcp -m conntrack --ctorigdst {HUB} --ctorigdstport {port} --ctdir ORIGINAL ! --ctorigsrc {MONITORING}/32 -j DROP" in rules


@needs_bash
def test_hostapd_rules_are_unchanged_by_default():
    result = run_script(FIREWALL, "hub", "--wifi-if", "wlan0", "--uplink-if", "eth0", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "ufw route deny in on wlan0 out on eth0" in result.stdout
    assert "--ctstate DNAT" not in result.stdout and "br-agri-hub" not in result.stdout


@needs_bash
@pytest.mark.parametrize("args", [
    ("hub", "--field-ap", "mikrotik"),
    ("hub", "--field-ap", "mikrotik", "--field-if", "enp3s0"),
    ("hub", "--field-ap", "mikrotik", "--field-if", "bad if", "--cloud-address", "203.0.113.10"),
    ("hub", "--field-ap", "openwrt", "--field-if", "enp3s0", "--cloud-address", "203.0.113.10"),
])
def test_one_nic_mode_needs_its_values_when_applying(args):
    assert run_script(FIREWALL, *args).returncode == 2


@needs_bash
def test_one_nic_block_is_written_once(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "ufw", body='[ "$1" = status ] && echo "Status: active"')
    rules = tmp_path / "after.rules"
    rules.write_text("*filter\nCOMMIT\n", encoding="utf-8", newline="\n")
    env = {**path_env(posix(tools)), "UFW_AFTER_RULES": posix(rules)}
    for _ in range(2):
        result = run_script(FIREWALL, *LAN, env=env)
        assert result.returncode == 0, result.stderr
    text = rules.read_text(encoding="utf-8")
    assert text.count("# BEGIN agri docker-user") == 1
    assert "--ctstate DNAT ! -i enp3s0" in text
