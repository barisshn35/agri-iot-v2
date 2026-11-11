from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from conftest import base_env_data

from agri_exp.collect import parse_outage_stdout
from agri_exp.envconfig import build_env
from agri_exp.remote import TIMEOUT_RC, CommandError, Commands, DryRunExecutor, RemoteCmd, SshExecutor, split_devices

FAKE_SSH = str(Path(__file__).with_name("fake_ssh.py"))


@pytest.fixture
def env(tmp_path):
    data = base_env_data(tmp_path)
    data["ssh"] = {"user": "agri", "identity_file": "/keys/id", "options": ["-o", "StrictHostKeyChecking=accept-new"]}
    return build_env(data)


@pytest.fixture
def ssh(env, tmp_path, monkeypatch):
    log = tmp_path / "ssh.log"
    monkeypatch.setenv("FAKE_SSH_LOG", str(log))
    executor = SshExecutor(env, ssh_program=(sys.executable, FAKE_SSH), local_shell=(sys.executable, FAKE_SSH, "local"))
    executor.log_path = log
    return executor


def logged(executor):
    return [json.loads(line) for line in executor.log_path.read_text(encoding="utf-8").splitlines()]


def test_direct_connection_with_inventory_address_and_no_jump(ssh):
    assert ssh.run(RemoteCmd("edge2", ("echo", "hi"), "greet")).stdout.strip() == "hello from fake ssh"
    argv = logged(ssh)[0]
    assert "-J" not in argv
    assert "agri@10.20.0.22" in argv
    assert argv[-2:] == ["--", "echo hi"]
    assert "BatchMode=yes" in argv
    assert "/keys/id" in argv
    assert "StrictHostKeyChecking=accept-new" in argv


def test_monitoring_commands_run_locally_without_ssh_options(ssh):
    ssh.run(RemoteCmd("monitoring", ("chronyc", "-c", "tracking"), "clock"))
    argv = logged(ssh)[0]
    assert argv == ["local", "chronyc -c tracking"]


def router_installed_files() -> list[str]:
    setup = (Path(__file__).resolve().parents[2] / "router" / "setup-router.sh").read_text(encoding="utf-8")
    scripts = re.search(r"^SCRIPTS=\(([^)]*)\)", setup, re.MULTILINE).group(1).split()
    installed = re.findall(r'install -m \d+ "\$ROUTER_DIR/[^"]+" "\$INSTALL_DIR/([^"$]+)"', setup)
    assert {"lib/common.sh", "profiles.conf", "router.conf"} <= set(installed)
    return sorted(set(scripts) | set(installed))


def test_router_hash_covers_every_installed_router_file(env):
    command = Commands(env).router_scripts_hash()
    assert command.vm == "router" and command.argv[0] == "sha256sum"
    assert all(path.startswith("/opt/agri-router/") for path in command.argv[1:])
    hashed = [path.removeprefix("/opt/agri-router/") for path in command.argv[1:]]
    assert sorted(hashed) == router_installed_files()
    assert {"lib/common.sh", "boot.sh", "setup-router.sh", "router.conf"} <= set(hashed)


def test_router_commands_use_sudo_n(ssh, env):
    commands = Commands(env)
    assert commands.wan_profile("good").shell() == "sudo -n /opt/agri-router/wan-profile.sh good"
    assert commands.counters_show().shell() == "sudo -n /opt/agri-router/traffic-counters.sh show"
    assert commands.outage_stop().shell() == "sudo -n pkill -TERM -x outage.sh"


def test_compose_commands_use_bash_in_the_compose_folder(env):
    commands = Commands(env)
    assert commands.fleet_start("edge1").shell() == "cd ~/agri-iot-v2/infra/compose && bash compose.sh --vm edge up -d vsensors"
    assert commands.fleet_stop("edge1").shell() == "cd ~/agri-iot-v2/infra/compose && bash compose.sh --vm edge stop vsensors"
    assert commands.stack_stop("edge1").shell() == "cd ~/agri-iot-v2/infra/compose && bash stop-services.sh --vm edge"
    assert "--no-infra" in commands.switch_up("fog", "fog", "good", "direct", "off", {}).argv
    assert commands.infra_status("edge2").argv == (
        "docker", "ps", "-a", "--filter", "label=com.docker.compose.project=agri-edge", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}",
    )
    assert commands.switch_reset("edge1", "fog").shell() == "cd ~/agri-iot-v2/infra/compose && bash switch-placement.sh fog --vm edge --reset-state --no-up"


def test_clock_command_reads_tracking_sources_and_sourcestats_without_name_lookups(env):
    assert Commands(env).chrony("edge1").shell() == "chronyc -n -c -m tracking sources sourcestats"


def test_failure_raises_with_exit_code_and_stderr(ssh):
    with pytest.raises(CommandError) as caught:
        ssh.run(RemoteCmd("fog", ("fail",), "broken"))
    assert caught.value.result.rc == 7
    assert "it broke" in str(caught.value)
    assert ssh.run(RemoteCmd("fog", ("fail",), "broken", check=False)).rc == 7


def test_outage_stream_is_read_from_the_real_process(ssh, env):
    command = Commands(env).outage(30, "link", 120.0)
    result = ssh.start(command).wait(command.timeout_s)
    assert result.rc == 0
    assert parse_outage_stdout(result.stdout) == {"down_ts": 1790000000.125, "up_ts": 1790000030.5}
    assert "log line" in result.stderr


def test_outage_exit_code_passes_through(ssh, env, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_RC", "4")
    assert ssh.start(Commands(env).outage(30, "link", 120.0)).wait(60).rc == 4


def test_timeout_kills_the_client_and_keeps_partial_stdout(ssh, env, monkeypatch):
    monkeypatch.setenv("FAKE_SSH_MODE", "slow")
    result = ssh.start(Commands(env).outage(30, "link", 120.0)).wait(3)
    assert result.rc == TIMEOUT_RC
    assert parse_outage_stdout(result.stdout)["down_ts"] == 1790000000.125
    assert parse_outage_stdout(result.stdout)["up_ts"] is None


def test_missing_ssh_binary_is_rc_127(env):
    executor = SshExecutor(env, ssh_program=("this-program-does-not-exist",))
    assert executor.run(RemoteCmd("fog", ("true",), "x", check=False)).rc == 127


def test_quoting_keeps_arguments_whole_and_home_expandable():
    command = RemoteCmd("fog", ("cat", "a b;rm -rf /"), "x", cwd="~/agri iot")
    assert command.shell() == "cd ~/'agri iot' && cat 'a b;rm -rf /'"


def test_dry_run_executes_nothing(env):
    lines = []
    executor = DryRunExecutor(env, lines.append)
    assert executor.run(RemoteCmd("fog", ("reboot",), "x")).rc == 0
    assert lines == ["    [fog 10.20.0.12] $ reboot"]


@pytest.mark.parametrize(
    ("total", "parts", "expected"),
    [(10, 2, [5, 5]), (1000, 3, [334, 333, 333]), (7, 1, [7])],
)
def test_split_devices(total, parts, expected):
    assert split_devices(total, parts) == expected


def test_split_devices_needs_an_edge():
    with pytest.raises(ValueError):
        split_devices(10, 0)
