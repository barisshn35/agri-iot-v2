import os
import re
import subprocess
import sys

import pytest
import yaml

from agri_infra import inventory, netplan, promsd
from conftest import BASH, COMPOSE, INFRA, REPO, fake_tool, needs_bash, path_env, posix, run_script

FIREWALL = INFRA / "firewall-role.sh"
FORWARD = INFRA / "access" / "forward-hub.sh"
MONITORING = "10.20.0.10"
HUB = "10.30.0.2"
FIELD = "192.168.50.0/24"
TUNNEL_PORTS = ["22", "9100", "1883", "9108", "9110", "9111", "9112", "9234"]


def raw_inventory():
    return yaml.safe_load((INFRA / "inventory.yml").read_text(encoding="utf-8"))


def hub_dry(*args):
    result = run_script(FIREWALL, "hub", "--wifi-if", "wlan0", "--uplink-if", "eth0", "--dry-run", *args)
    assert result.returncode == 0, result.stderr
    return result.stdout


def forward_dry(*args):
    result = run_script(FORWARD, "--mgmt-if", "ens192", "--dry-run", *args)
    assert result.returncode == 0, result.stderr
    return result.stdout


def write_inventory(tmp_path, change):
    raw = raw_inventory()
    change(raw)
    path = tmp_path / "inventory.yml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return posix(path)


def run_with_tools(tools, script, *args):
    folder = re.sub(r"^([A-Za-z]):", lambda match: "/" + match.group(1).lower(), posix(tools))
    command = f'export PATH="{folder}:$PATH"; "$@"'
    env = {**os.environ, "PYTHON": sys.executable}
    return subprocess.run([BASH, "-c", command, "run", "bash", posix(script), *args], capture_output=True, text=True, env=env, timeout=120)


def test_hub_client_example_routes_only_the_two_networks():
    text = (INFRA / "access" / "hub.conf.example").read_text(encoding="utf-8")
    assert re.search(r"^PrivateKey =\s*$", text, re.M)
    assert re.search(r"^PublicKey =\s*$", text, re.M)
    assert re.search(r"^Endpoint =\s*$", text, re.M)
    allowed = re.search(r"^AllowedIPs = (.+)$", text, re.M).group(1)
    assert {item.strip() for item in allowed.split(",")} == {"10.30.0.0/24", "10.20.0.0/24"}
    assert "0.0.0.0" not in text and "::/0" not in text
    assert int(re.search(r"^PersistentKeepalive = (\d+)$", text, re.M).group(1)) > 0
    assert f"Address = {raw_inventory()['field_hub']['vpn_ip']}/32" in text


def test_monitoring_has_a_persistent_route_to_the_vpn_through_access():
    inv = inventory.load()
    data = yaml.safe_load(netplan.render(netplan.host_vars(inv, inv.hosts["monitoring"])))
    routes = data["network"]["ethernets"]["ens192"]["routes"]
    assert {"to": "10.30.0.0/24", "via": "10.20.0.5"} in routes
    assert {"to": "default", "via": "10.20.0.1"} in routes


@pytest.mark.parametrize("name", ["access", "cloud", "fog", "router", "edge1"])
def test_other_vms_get_no_vpn_route(name):
    inv = inventory.load()
    assert "10.30.0.0/24" not in netplan.render(netplan.host_vars(inv, inv.hosts[name]))


def test_no_vpn_route_when_wireguard_runs_on_monitoring(tmp_path):
    def change(raw):
        raw["vms"] = [vm for vm in raw["vms"] if vm["role"] != "access"]
        raw["access_host"] = "monitoring"

    inv = inventory.load(write_inventory(tmp_path, change))
    assert "10.30.0.0/24" not in netplan.render(netplan.host_vars(inv, inv.hosts["monitoring"]))
    values = inventory.export_values(inv)
    assert values["ACCESS_ON_MONITORING"] == "1"
    assert values["HUB_MONITOR_SOURCE"] == "10.30.0.1"


def test_export_values_for_the_hub():
    values = inventory.export_values(inventory.load())
    assert values["HUB_VPN_IP"] == HUB
    assert values["HUB_MONITOR_SOURCE"] == MONITORING
    assert values["HUB_FIELD_CIDR"] == FIELD
    assert values["HUB_PUBLISHED_PORTS"].split() == ["1883", "9108", "9110", "9111", "9112", "9234"]


def test_hub_ports_are_what_compose_publishes():
    text = (COMPOSE / "hub" / "docker-compose.yml").read_text(encoding="utf-8")
    published = set(re.findall(r'"\$\{MGMT_IP:-127\.0\.0\.[12]\}:(\d+):\d+"', text))
    assert published == {str(port) for port in raw_inventory()["field_hub"]["published_ports"]}


def test_every_hub_job_has_a_committed_target_on_the_vpn_address():
    targets = promsd.all_targets(inventory.load())
    ports = raw_inventory()["metrics_ports"]
    for job in promsd.HUB_JOBS:
        assert targets[job][-1] == {"targets": [f"{HUB}:{ports[job]}"], "labels": {"vm": "hub", "role": "hub"}}


@needs_bash
def test_ufw_tunnel_ports_only_from_monitoring_on_the_wg_interface():
    output = hub_dry()
    found = re.findall(r"ufw allow in on wg0 from (\S+) to any port (\d+) proto tcp", output)
    assert [port for _, port in found] == TUNNEL_PORTS
    assert {source for source, _ in found} == {MONITORING}


@needs_bash
def test_ufw_field_ports_only_from_the_field_network():
    output = hub_dry()
    assert f"ufw allow from {FIELD} to any port 1883 proto tcp" in output
    assert f"ufw allow from {FIELD} to any port 8883 proto tcp" in output
    assert f"ufw allow from {FIELD} to any port 123 proto udp" in output


@needs_bash
def test_ssh_only_from_the_uplink_and_from_monitoring_on_the_tunnel():
    output = hub_dry()
    assert "ufw allow in on eth0 to any port 22 proto tcp" in output
    assert f"ufw allow in on wg0 from {MONITORING} to any port 22 proto tcp" in output
    assert len(re.findall(r"ufw allow .*port 22 ", output)) == 2
    assert f"ufw delete allow from {FIELD} to any port 22 proto tcp" in output


@needs_bash
def test_no_internet_from_the_field_network():
    output = hub_dry()
    assert "ufw default deny routed" in output
    assert "ufw route deny in on wlan0 out on eth0" in output
    assert "MASQUERADE" not in output


@needs_bash
def test_docker_user_covers_every_published_port():
    output = hub_dry()
    for port in raw_inventory()["field_hub"]["published_ports"]:
        assert f"-A DOCKER-USER ! -i wg0 -p tcp -m conntrack --ctorigdst {HUB} --ctorigdstport {port} --ctdir ORIGINAL -j DROP" in output
        assert f"-A DOCKER-USER -p tcp -m conntrack --ctorigdst {HUB} --ctorigdstport {port} --ctdir ORIGINAL ! --ctorigsrc {MONITORING}/32 -j DROP" in output


@needs_bash
def test_docker_user_keeps_the_field_listeners_to_the_field_network():
    output = hub_dry()
    for port in (1883, 8883):
        assert f"--ctorigdst 192.168.50.1 --ctorigdstport {port} --ctdir ORIGINAL ! --ctorigsrc {FIELD} -j DROP" in output
    rules = [line.strip() for line in output.splitlines() if line.strip().startswith("-A DOCKER-USER")]
    assert rules[-1] == "-A DOCKER-USER -j RETURN"
    assert not [rule for rule in rules if "1883" in rule and "--ctorigdst" not in rule]


@needs_bash
def test_hub_role_needs_the_interfaces_when_applying():
    result = run_script(FIREWALL, "hub")
    assert result.returncode == 2
    assert "--wifi-if" in result.stderr


@needs_bash
def test_hub_block_is_written_once(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "ufw", body='[ "$1" = status ] && echo "Status: active"')
    rules = tmp_path / "after.rules"
    rules.write_text("*filter\nCOMMIT\n", encoding="utf-8", newline="\n")
    env = {**path_env(posix(tools)), "UFW_AFTER_RULES": posix(rules)}
    for _ in range(2):
        result = run_script(FIREWALL, "hub", "--wifi-if", "wlan0", "--uplink-if", "eth0", env=env)
        assert result.returncode == 0, result.stderr
    text = rules.read_text(encoding="utf-8")
    assert text.count("# BEGIN agri docker-user") == 1
    calls = (tools / "calls.log").read_text()
    assert calls.count("ufw reload") == 1


@needs_bash
def test_forward_only_from_monitoring_to_the_hub_on_the_listed_ports():
    output = forward_dry()
    found = re.findall(r"ufw route allow in on (\S+) out on (\S+) from (\S+) to (\S+) port (\d+) proto tcp", output)
    assert [item[4] for item in found] == TUNNEL_PORTS
    assert {item[:4] for item in found} == {("ens192", "wg0", MONITORING, HUB)}
    assert "ufw default deny routed" in output


ANSWER = "-m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
RETURN_ONLY = [
    f"-A ufw-before-input -i wg0 -s {HUB}/32 {ANSWER}",
    f"-A ufw-before-input -i wg0 -s {HUB}/32 -j DROP",
    f"-A ufw-before-forward -i wg0 -s {HUB}/32 {ANSWER}",
    f"-A ufw-before-forward -i wg0 -s {HUB}/32 -d {MONITORING}/32 -p udp --dport 123 -j ACCEPT",
    f"-A ufw-before-forward -i wg0 -s {HUB}/32 -j DROP",
]
BEFORE_RULES = "*filter\n:ufw-before-input - [0:0]\n:ufw-before-forward - [0:0]\n# End required lines\n-A ufw-before-forward -p icmp --icmp-type echo-request -j ACCEPT\nCOMMIT\n"


def rule_lines(text):
    return [line.strip() for line in text.splitlines() if line.strip().startswith("-A ufw-before-") and HUB in line]


def forward_with_before_rules(tmp_path, before_rules, runs=1):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "id", body="echo 0")
    fake_tool(tools, "ufw")
    fake_tool(tools, "iptables")
    rules = tmp_path / "before.rules"
    rules.write_text(before_rules, encoding="utf-8", newline="\n")
    folder = re.sub(r"^([A-Za-z]):", lambda match: "/" + match.group(1).lower(), posix(tools))
    command = f'export PATH="{folder}:$PATH" UFW_BEFORE_RULES="{posix(rules)}"; "$@"'
    env = {**os.environ, "PYTHON": sys.executable}
    results = [
        subprocess.run([BASH, "-c", command, "run", "bash", posix(FORWARD), "--mgmt-if", "ens192"], capture_output=True, text=True, env=env, timeout=120)
        for _ in range(runs)
    ]
    return results, rules, tools / "calls.log"


@needs_bash
def test_dry_run_lets_the_hub_only_answer():
    assert rule_lines(forward_dry()) == RETURN_ONLY


@needs_bash
def test_dry_run_allows_no_new_connection_from_the_hub():
    output = forward_dry()
    assert not re.search(rf"ufw route allow .*from {re.escape(HUB)}\b", output)
    assert "--ctstate NEW" not in output


@needs_bash
def test_return_rule_comes_before_the_drop_in_each_chain():
    for chain in ("ufw-before-input", "ufw-before-forward"):
        rules = [rule for rule in rule_lines(forward_dry()) if rule.startswith(f"-A {chain} ")]
        assert "ESTABLISHED,RELATED -j ACCEPT" in rules[0]
        assert rules[-1].endswith("-j DROP")


@needs_bash
def test_ntp_to_monitoring_is_the_only_new_connection_from_the_hub():
    accepted = [rule for rule in rule_lines(forward_dry()) if rule.endswith("-j ACCEPT") and "ESTABLISHED,RELATED" not in rule]
    assert accepted == [f"-A ufw-before-forward -i wg0 -s {HUB}/32 -d {MONITORING}/32 -p udp --dport 123 -j ACCEPT"]


@needs_bash
def test_dry_run_keeps_the_rule_when_access_runs_on_monitoring(tmp_path):
    def change(raw):
        raw["access_host"] = "monitoring"
        raw["vms"] = [vm for vm in raw["vms"] if vm["name"] != "access"]

    output = forward_dry("--inventory", write_inventory(tmp_path, change))
    source = "10.30.0.1"
    assert rule_lines(output) == [
        f"-A ufw-before-input -i wg0 -s {HUB}/32 {ANSWER}",
        f"-A ufw-before-input -i wg0 -s {HUB}/32 -d {source}/32 -p udp --dport 123 -j ACCEPT",
        f"-A ufw-before-input -i wg0 -s {HUB}/32 -j DROP",
        f"-A ufw-before-forward -i wg0 -s {HUB}/32 {ANSWER}",
        f"-A ufw-before-forward -i wg0 -s {HUB}/32 -j DROP",
    ]
    assert "ufw route allow" not in output


@needs_bash
def test_rules_go_ahead_of_every_stock_rule_and_are_written_once(tmp_path):
    results, rules, calls = forward_with_before_rules(tmp_path, BEFORE_RULES, runs=2)
    assert [result.returncode for result in results] == [0, 0], results[0].stderr
    lines = rules.read_text(encoding="utf-8").splitlines()
    assert lines.count("# BEGIN agri hub-return-only") == 1
    assert rule_lines("\n".join(lines)) == RETURN_ONLY
    assert lines.index("# End required lines") < lines.index("# BEGIN agri hub-return-only")
    assert lines.index("# END agri hub-return-only") < lines.index("-A ufw-before-forward -p icmp --icmp-type echo-request -j ACCEPT")
    assert calls.read_text().count("ufw reload") == 1


@needs_bash
def test_refuses_a_rules_file_without_the_required_mark(tmp_path):
    results, rules, calls = forward_with_before_rules(tmp_path, "*filter\nCOMMIT\n")
    assert results[0].returncode == 1
    assert not calls.exists() or "ufw route" not in calls.read_text()
    assert "End required lines" in results[0].stderr
    assert rules.read_text(encoding="utf-8") == "*filter\nCOMMIT\n"


@needs_bash
def test_forward_opens_ssh_to_the_hub_only_from_monitoring():
    found = re.findall(r"ufw route allow .*port 22 .*", forward_dry())
    assert len(found) == 1
    assert f"from {MONITORING} to {HUB} port 22 proto tcp" in found[0]


def test_server_nat_keeps_the_monitoring_source():
    text = (INFRA / "access" / "wg0.conf.example").read_text(encoding="utf-8")
    rules = re.findall(r"^Post(?:Up|Down) = (iptables .*)$", text, re.M)
    assert rules
    for rule in rules:
        assert "-s @VPN_CIDR@ -o @MGMT_IF@" in rule
        assert "-o wg0" not in rule and "-o %i" not in rule


@needs_bash
def test_forward_refuses_nat_towards_the_tunnel(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "id", body="echo 0")
    fake_tool(tools, "ufw")
    fake_tool(tools, "iptables", body='echo "-A POSTROUTING -o wg0 -j MASQUERADE"')
    result = run_with_tools(tools, FORWARD, "--mgmt-if", "ens192")
    assert result.returncode == 1
    assert "Monitoring address" in result.stderr
    assert "ufw route" not in (tools / "calls.log").read_text()


@needs_bash
def test_forward_applies_rules_with_fake_tools(tmp_path, monkeypatch):
    rules = tmp_path / "before.rules"
    rules.write_text(BEFORE_RULES, encoding="utf-8", newline="\n")
    monkeypatch.setenv("UFW_BEFORE_RULES", posix(rules))
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "id", body="echo 0")
    fake_tool(tools, "ufw")
    fake_tool(tools, "iptables", body='echo "-A POSTROUTING -s 10.30.0.0/24 -o ens192 -j MASQUERADE"')
    result = run_with_tools(tools, FORWARD, "--mgmt-if", "ens192")
    assert result.returncode == 0, result.stderr
    assert (tools / "calls.log").read_text().count("ufw route allow") == len(TUNNEL_PORTS)


@needs_bash
def test_forward_is_not_needed_when_wireguard_runs_on_monitoring(tmp_path):
    def change(raw):
        raw["vms"] = [vm for vm in raw["vms"] if vm["role"] != "access"]
        raw["access_host"] = "monitoring"

    path = write_inventory(tmp_path, change)
    result = run_script(FORWARD, "--inventory", path, "--dry-run")
    assert result.returncode == 0
    assert "nothing to forward" in result.stdout
    assert "ufw route" not in result.stdout
    assert re.findall(r"from (\S+) to any port 9100", hub_dry("--inventory", path)) == ["10.30.0.1"]


def test_operator_steps_are_documented():
    text = (REPO / "docs" / "field-system.md").read_text(encoding="utf-8")
    assert "forward-hub.sh" in text
    assert "10.30.0.0/24 via 10.20.0.5" in text
    assert "gen-client-key.sh hub" in text
    assert "add-peer.sh hub" in text


@needs_bash
def test_chrony_server_takes_several_networks_and_an_upstream():
    result = run_script(INFRA / "chrony" / "setup.sh", "server", "--allow", "192.168.50.0/24", "--allow", "10.30.0.2/32", "--upstream", f"server {MONITORING} iburst", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert f"server {MONITORING} iburst" in result.stdout
    assert "allow 192.168.50.0/24" in result.stdout and "allow 10.30.0.2/32" in result.stdout
    assert "local stratum 10 orphan" in result.stdout
    assert "pool ntp.ubuntu.com" not in result.stdout

