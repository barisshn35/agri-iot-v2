import re

import pytest
import yaml

from conftest import COMPOSE, INFRA, fake_tool, needs_bash, path_env, posix, run_script

SCRIPT = INFRA / "firewall-role.sh"
RULE_9111 = "-m conntrack --ctorigdstport 9111 --ctdir ORIGINAL"


def dry(role, *args):
    result = run_script(SCRIPT, role, "--dry-run", *args)
    assert result.returncode == 0, result.stderr
    return result.stdout


def ssh_sources(output):
    return re.findall(r"ufw allow from (\S+) to any port 22 proto tcp", output)


@needs_bash
@pytest.mark.parametrize("role", ["cloud", "fog", "router", "edge"])
def test_ssh_only_from_the_access_and_monitoring_vms(role):
    assert ssh_sources(dry(role)) == ["10.20.0.5", "10.20.0.10"]


@needs_bash
def test_monitoring_takes_ssh_only_from_the_access_vm():
    assert ssh_sources(dry("monitoring")) == ["10.20.0.5"]


@needs_bash
def test_ssh_sources_come_from_the_inventory(tmp_path):
    raw = yaml.safe_load((INFRA / "inventory.yml").read_text(encoding="utf-8"))
    for vm in raw["vms"]:
        if vm["role"] == "access":
            vm["mgmt_ip"] = "10.20.0.6"
        if vm["role"] == "monitoring":
            vm["mgmt_ip"] = "10.20.0.9"
    path = tmp_path / "inventory.yml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert ssh_sources(dry("edge", "--inventory", str(path).replace("\\", "/"))) == ["10.20.0.6", "10.20.0.9"]


@needs_bash
def test_access_role_takes_ssh_from_vpn_and_opens_wireguard():
    output = dry("access")
    assert ssh_sources(output) == ["10.30.0.0/24", "10.20.0.10"]
    assert "allow 51820/udp" in output


@needs_bash
def test_extra_ssh_source_is_explicit():
    assert ssh_sources(dry("edge", "--also-ssh-from", "10.20.0.40")) == ["10.20.0.5", "10.20.0.10", "10.20.0.40"]
    assert run_script(SCRIPT, "edge", "--also-ssh-from", "any", "--dry-run").returncode == 2


@needs_bash
def test_template_ssh_rule_is_removed():
    assert "delete allow from 10.20.0.0/24 to any port 22" in dry("edge")


@needs_bash
@pytest.mark.parametrize("role", ["access", "monitoring", "cloud", "fog", "router", "edge"])
def test_node_exporter_only_from_monitoring(role):
    sources = re.findall(r"allow from (\S+) to any port 9100 proto tcp", dry(role))
    wanted = ["10.20.0.10", "172.28.0.0/24"] if role == "monitoring" else ["10.20.0.10"]
    assert sources == wanted


@needs_bash
@pytest.mark.parametrize("role", ["cloud", "fog", "edge"])
def test_cadvisor_only_from_monitoring(role):
    output = dry(role)
    assert re.findall(r"allow from (\S+) to any port 9111 proto tcp", output) == ["10.20.0.10"]
    assert f"-A DOCKER-USER -p tcp {RULE_9111} ! --ctorigsrc 10.20.0.10/32 -j DROP" in output


@needs_bash
@pytest.mark.parametrize("role", ["access", "monitoring", "router"])
def test_no_docker_user_block_without_published_ports(role):
    assert "DOCKER-USER" not in dry(role)


@needs_bash
def test_fog_monitor_listener_is_closed_for_everyone_else():
    output = dry("fog")
    assert "--ctorigdstport 1884 --ctdir ORIGINAL ! --ctorigsrc 10.20.0.10/32 -j DROP" in output
    assert "--ctorigdstport 1883" not in output


@needs_bash
def test_every_published_mgmt_port_is_in_the_block():
    raw = yaml.safe_load((INFRA / "inventory.yml").read_text(encoding="utf-8"))
    for role, ports in raw["published_mgmt_ports"].items():
        output = dry(role)
        found = sorted(int(port) for port in re.findall(r"--ctorigdstport (\d+)", output))
        assert found == sorted(ports), role


@pytest.mark.parametrize("role", ["fog", "cloud", "edge"])
def test_inventory_lists_exactly_what_compose_publishes_on_mgmt(role):
    text = (COMPOSE / role / "docker-compose.yml").read_text(encoding="utf-8")
    published = set(re.findall(r'"\$\{MGMT_IP:-127\.0\.0\.1\}:(\d+):\d+"', text))
    raw = yaml.safe_load((INFRA / "inventory.yml").read_text(encoding="utf-8"))
    allowed = {str(port) for port in raw["published_mgmt_ports"][role]}
    if role == "cloud":
        published.discard("8883")
    assert published == allowed


@needs_bash
def test_router_allows_forwarding_between_wans():
    output = dry("router")
    assert "route allow from 10.10.2.0/24 to 10.10.3.0/24" in output
    assert "route allow from 10.10.3.0/24 to 10.10.2.0/24" in output


@needs_bash
def test_iperf_ports_match_the_router_validation():
    output = dry("cloud")
    assert "allow from 10.10.2.0/24 to any port 5201 proto tcp" in output
    assert "allow from 10.10.2.0/24 to any port 5201 proto udp" in output


@needs_bash
def test_access_on_monitoring_is_read_from_the_inventory(tmp_path):
    raw = yaml.safe_load((INFRA / "inventory.yml").read_text(encoding="utf-8"))
    raw["vms"] = [vm for vm in raw["vms"] if vm["role"] != "access"]
    raw["access_host"] = "monitoring"
    path = tmp_path / "inventory.yml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    output = dry("monitoring", "--inventory", str(path).replace("\\", "/"))
    assert ssh_sources(output) == ["10.30.0.0/24"]
    assert "allow 51820/udp" in output
    assert ssh_sources(dry("edge", "--inventory", str(path).replace("\\", "/"))) == ["10.20.0.10"]


@needs_bash
@pytest.mark.parametrize("args", [["moon"], ["fog", "edge"], ["fog", "--bogus"], ["--dry-run"]])
def test_argument_validation(args):
    assert run_script(SCRIPT, *args).returncode == 2


@needs_bash
def test_block_is_written_once_and_ufw_rules_ran(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "ufw", body='[ "$1" = status ] && echo "Status: active"')
    rules = tmp_path / "after.rules"
    rules.write_text("*filter\nCOMMIT\n", encoding="utf-8", newline="\n")
    env = {**path_env(posix(tools)), "UFW_AFTER_RULES": posix(rules)}
    first = run_script(SCRIPT, "edge", env=env)
    assert first.returncode == 0, first.stderr
    text_after_first = rules.read_bytes()
    second = run_script(SCRIPT, "edge", env=env)
    assert second.returncode == 0, second.stderr
    assert rules.read_bytes() == text_after_first
    text = text_after_first.decode()
    assert text.startswith("*filter\nCOMMIT\n")
    assert text.count("# BEGIN agri docker-user") == 1
    assert text.count(RULE_9111) == 1
    assert "unchanged" in second.stdout
    calls = (tools / "calls.log").read_text()
    assert calls.count("ufw reload") == 1
    assert "ufw allow from 10.20.0.5 to any port 22 proto tcp" in calls


@needs_bash
def test_block_changes_with_the_role_without_duplicates(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "ufw")
    rules = tmp_path / "after.rules"
    rules.write_text("*filter\nCOMMIT\n", encoding="utf-8", newline="\n")
    env = {**path_env(posix(tools)), "UFW_AFTER_RULES": posix(rules)}
    assert run_script(SCRIPT, "edge", env=env).returncode == 0
    assert run_script(SCRIPT, "fog", env=env).returncode == 0
    text = rules.read_text()
    assert text.count("# BEGIN agri docker-user") == 1
    assert "--ctorigdstport 1884" in text and "--ctorigdstport 9109" not in text


@needs_bash
def test_dry_run_leaves_after_rules_alone(tmp_path):
    rules = tmp_path / "after.rules"
    rules.write_text("original\n")
    result = run_script(SCRIPT, "fog", "--dry-run", env={"UFW_AFTER_RULES": posix(rules)})
    assert result.returncode == 0
    assert rules.read_text() == "original\n"
