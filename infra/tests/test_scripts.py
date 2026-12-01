import os
import re
import shutil
import subprocess

import pytest

from conftest import BASH, COMPOSE, INFRA, fake_tool, needs_bash, path_env, posix, run_script

SCRIPTS = sorted(path for path in INFRA.rglob("*.sh") if ".venv" not in path.parts and "out" not in path.parts)
SCRIPT_NAMES = {path.relative_to(INFRA).as_posix() for path in SCRIPTS}
INVALID = {
    "firewall-role.sh": ["moon"],
    "edge-new.sh": ["x"],
    "template/prepare.sh": [],
    "chrony/setup.sh": ["client"],
    "chrony/skew.sh": ["--bogus"],
    "verify.sh": ["--bogus"],
    "quota.sh": ["--edges", "-1"],
    "netplan/render.sh": [],
    "netplan/install.sh": [],
    "prometheus/gen-targets.sh": ["--bogus"],
    "access/setup-access.sh": ["--bogus"],
    "access/add-peer.sh": [],
    "access/gen-client-key.sh": [],
    "access/forward-hub.sh": ["--bogus"],
    "compose/compose.sh": [],
    "compose/switch-placement.sh": [],
    "compose/stop-services.sh": ["--vm", "router"],
    "textfile-writer.sh": ["--user", "Bad Name"],
    "tests/netns-firewall.sh": [],
}
VALID = {
    "firewall-role.sh": ["fog"],
    "edge-new.sh": ["3"],
    "template/prepare.sh": ["--ntp-server", "10.20.0.10", "--mgmt-cidr", "10.20.0.0/24"],
    "chrony/setup.sh": ["client", "--server", "10.20.0.10"],
    "chrony/skew.sh": [],
    "verify.sh": ["--host", "fog"],
    "quota.sh": ["--edges", "2"],
    "netplan/render.sh": ["fog"],
    "prometheus/gen-targets.sh": [],
    "access/setup-access.sh": ["--mgmt-if", "ens160"],
    "access/add-peer.sh": ["laptop", "A" * 43 + "=", "10.30.0.2"],
    "access/gen-client-key.sh": ["laptop"],
    "access/forward-hub.sh": ["--mgmt-if", "ens160"],
    "compose/compose.sh": ["--vm", "fog", "ps"],
    "compose/switch-placement.sh": ["fog", "--vm", "fog"],
    "compose/stop-services.sh": ["--vm", "fog"],
    "textfile-writer.sh": ["--user", "agri"],
}


def test_every_script_is_listed():
    assert SCRIPT_NAMES == set(INVALID)


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_lf_shebang_strict_mode(path):
    data = path.read_bytes()
    assert data.startswith(b"#!/usr/bin/env bash\n")
    assert b"\r" not in data
    assert b"set -euo pipefail" in data


@needs_bash
@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_bash_syntax(path):
    result = subprocess.run([BASH, "-n", posix(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@needs_bash
@pytest.mark.parametrize("name", sorted(INVALID))
def test_rejects_invalid_arguments(name):
    extra = [] if name in ("netplan/install.sh",) else ["--dry-run"]
    result = run_script(INFRA / name, *INVALID[name], *extra)
    assert result.returncode == 2, (name, result.stdout, result.stderr)


@needs_bash
@pytest.mark.parametrize("name", sorted(VALID))
def test_dry_run_succeeds(name, tmp_path, monkeypatch):
    before = {str(p): p.stat().st_mtime_ns for p in COMPOSE.rglob("*") if p.is_file()}
    args = ["--dry-run", *VALID[name]] if name == "compose/compose.sh" else [*VALID[name], "--dry-run"]
    result = run_script(INFRA / name, *args, env={"HOME": posix(tmp_path)}, cwd=tmp_path)
    assert result.returncode == 0, (name, result.stdout, result.stderr)
    assert list(tmp_path.iterdir()) == [], name
    after = {str(p): p.stat().st_mtime_ns for p in COMPOSE.rglob("*") if p.is_file()}
    assert before == after


@needs_bash
def test_netplan_install_dry_run(tmp_path):
    source = tmp_path / "fog.yaml"
    source.write_text("network: {version: 2}\n")
    result = run_script(INFRA / "netplan" / "install.sh", posix(source), "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "/etc/netplan/60-agri-iot.yaml" in result.stdout


def test_prepare_is_idempotent_by_construction_and_hardens():
    text = (INFRA / "template" / "prepare.sh").read_text(encoding="utf-8")
    for needle in ("cmp -s", "dpkg -s", "sha256sum -c", "set-timezone UTC", "docker-compose-plugin", "ufw default deny routed", "/var/lib/agri-iot/vsensors"):
        assert needle in text, needle
    assert "PasswordAuthentication no" in (INFRA / "template" / "sshd-hardening.conf").read_text(encoding="utf-8")


@needs_bash
def test_prepare_dry_run_prints_plan(tmp_path):
    result = run_script(INFRA / "template" / "prepare.sh", "--ntp-server", "10.20.0.10", "--mgmt-cidr", "10.20.0.0/24", "--dry-run", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "server 10.20.0.10 iburst" in result.stdout
    assert "--collector.textfile.directory" not in result.stdout
    assert "install -d -m 0755 -o root -g node_exporter /var/lib/node_exporter/textfile_collector" in result.stdout
    assert "install -d -m 0755 -o 10001 -g 10001 /var/lib/agri-iot/vsensors" in result.stdout
    assert "allow from 10.20.0.0/24 to any port 22" in result.stdout
    assert "nothing was changed" in result.stdout


@needs_bash
@pytest.mark.parametrize("args,group", [(["--user", "agri"], "agri"), (["--user", "agri", "--group", "agri-textfile"], "agri-textfile")])
def test_textfile_writer_opens_the_folder_to_the_writer_group(args, group):
    result = run_script(INFRA / "textfile-writer.sh", *args, "--dry-run", env={"SUDO_USER": ""})
    assert result.returncode == 0, result.stderr
    assert f"[dry-run] usermod -aG {group} agri" in result.stdout
    assert f"[dry-run] chown root:{group} /var/lib/node_exporter/textfile_collector" in result.stdout
    assert "[dry-run] chmod 2775 /var/lib/node_exporter/textfile_collector" in result.stdout


@needs_bash
@pytest.mark.parametrize("args", [[], ["--user", "root"], ["--user", "agri", "--group", "node_exporter"], ["--user", "agri", "--group", "Bad"]])
def test_textfile_writer_rejects(args):
    result = run_script(INFRA / "textfile-writer.sh", *args, "--dry-run", env={"SUDO_USER": ""})
    assert result.returncode == 2, (args, result.stdout, result.stderr)


def test_textfile_writer_uses_the_node_exporter_folder():
    script = (INFRA / "textfile-writer.sh").read_text(encoding="utf-8")
    prepare = (INFRA / "template" / "prepare.sh").read_text(encoding="utf-8")
    directory = re.search(r"^TEXTFILE_DIR=(\S+)$", prepare, re.M).group(1)
    assert re.search(r"^TEXTFILE_DIR=(\S+)$", script, re.M).group(1) == directory
    assert 'if [ -d "$TEXTFILE_DIR" ]; then' in prepare


def test_node_exporter_uses_the_router_textfile_directory():
    unit = (INFRA / "template" / "node_exporter.service").read_text(encoding="utf-8")
    prepare = (INFRA / "template" / "prepare.sh").read_text(encoding="utf-8")
    directory = re.search(r"^TEXTFILE_DIR=(\S+)$", prepare, re.M).group(1)
    assert f"--collector.textfile.directory={directory} " in unit.replace("\\\n", " ")
    router_conf = INFRA.parent / "router" / "router.conf"
    if router_conf.exists():
        assert re.search(r"^TEXTFILE_DIR=(\S+)$", router_conf.read_text(encoding="utf-8"), re.M).group(1) == directory


@needs_bash
def test_chrony_server_config(tmp_path):
    result = run_script(INFRA / "chrony" / "setup.sh", "server", "--allow", "10.20.0.0/24", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "allow 10.20.0.0/24" in result.stdout and "local stratum 10" in result.stdout


def chrony_config(stdout):
    return [line.removeprefix("  | ") for line in stdout.splitlines() if line.startswith("  | ")]


@needs_bash
@pytest.mark.parametrize("extra", [[], ["--upstream", "pool"]])
def test_chrony_server_pool_mode_is_the_default(extra):
    result = run_script(INFRA / "chrony" / "setup.sh", "server", "--allow", "10.20.0.0/24", *extra, "--dry-run")
    assert result.returncode == 0, result.stderr
    config = chrony_config(result.stdout)
    assert config[0] == "pool ntp.ubuntu.com iburst maxsources 4"
    assert "allow 10.20.0.0/24" in config and "local stratum 10 orphan" in config
    assert "chronyd -q" not in result.stdout


@needs_bash
def test_chrony_server_none_mode_is_its_own_reference():
    result = run_script(INFRA / "chrony" / "setup.sh", "server", "--allow", "10.20.0.0/24", "--upstream", "none", "--dry-run")
    assert result.returncode == 0, result.stderr
    config = chrony_config(result.stdout)
    assert not [line for line in config if re.match(r"(pool|server|peer|refclock)\b", line)]
    assert "local stratum 8" in config
    assert not [line for line in config if "orphan" in line]
    assert "allow 10.20.0.0/24" in config
    assert "makestep 1.0 3" in config and "driftfile /var/lib/chrony/chrony.drift" in config
    assert "chronyd -q" not in result.stdout
    assert "@" not in "\n".join(config)


@needs_bash
def test_chrony_server_none_mode_keeps_several_networks():
    result = run_script(INFRA / "chrony" / "setup.sh", "server", "--allow", "10.20.0.0/24", "--allow", "10.30.0.2/32", "--upstream", "none", "--dry-run")
    assert result.returncode == 0, result.stderr
    config = chrony_config(result.stdout)
    assert "allow 10.20.0.0/24" in config and "allow 10.30.0.2/32" in config


@needs_bash
def test_chrony_initial_step_is_a_one_time_command_not_a_source():
    result = run_script(INFRA / "chrony" / "setup.sh", "server", "--allow", "10.20.0.0/24", "--upstream", "none", "--initial-step", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert not [line for line in chrony_config(result.stdout) if "pool" in line]
    commands = [line.removeprefix("[dry-run] ") for line in result.stdout.splitlines() if line.startswith("[dry-run] ")]
    step = [index for index, command in enumerate(commands) if command.startswith("chronyd -q")]
    assert len(step) == 1
    assert "pool ntp.ubuntu.com iburst maxsources 4" in commands[step[0]]
    assert "port 0" in commands[step[0]] and "pidfile /run/chrony/initial-step.pid" in commands[step[0]]
    assert commands.index("systemctl restart chrony") < step[0] < commands.index("systemctl enable --now chrony")


@needs_bash
@pytest.mark.parametrize("extra", [[], ["--upstream", "pool"], ["--upstream", "server 10.20.0.10 iburst"]])
def test_chrony_initial_step_needs_none_mode(extra):
    result = run_script(INFRA / "chrony" / "setup.sh", "server", "--allow", "10.20.0.0/24", *extra, "--initial-step", "--dry-run")
    assert result.returncode == 2
    assert "--initial-step needs --upstream none" in result.stderr


CHRONY_MODES = {
    "client": ["client", "--server", "10.20.0.10"],
    "server": ["server", "--allow", "10.20.0.0/24"],
    "server-local": ["server", "--allow", "10.20.0.0/24", "--upstream", "none"],
    "server-local-step": ["server", "--allow", "10.20.0.0/24", "--upstream", "none", "--initial-step"],
}
STOPS_CHRONY = re.compile(r"timedatectl\s+set-ntp|systemctl\s+(?:\S+\s+)*(?:stop|disable|mask|kill)\s+(?:\S+\s+)*chrony")


@needs_bash
@pytest.mark.parametrize("mode", sorted(CHRONY_MODES))
def test_chrony_dry_run_enables_chrony_last(mode):
    result = run_script(INFRA / "chrony" / "setup.sh", *CHRONY_MODES[mode], "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "timedatectl set-ntp" not in result.stdout
    commands = [line.removeprefix("[dry-run] ") for line in result.stdout.splitlines() if line.startswith("[dry-run] ")]
    assert "systemctl enable --now chrony" in commands
    enable = commands.index("systemctl enable --now chrony")
    assert commands.index("systemctl restart chrony") < enable
    assert [command for command in commands[enable + 1:] if STOPS_CHRONY.search(command)] == []
    assert [command for command in commands[:enable] if STOPS_CHRONY.search(command)] == []
    assert commands[-1] == "systemctl enable --now chrony"


@needs_bash
@pytest.mark.parametrize("mode", sorted(CHRONY_MODES))
def test_chrony_logs_tracking_and_statistics_in_every_mode(mode):
    result = run_script(INFRA / "chrony" / "setup.sh", *CHRONY_MODES[mode], "--dry-run")
    assert result.returncode == 0, result.stderr
    config = chrony_config(result.stdout)
    assert "logdir /var/log/chrony" in config
    assert "log tracking statistics" in config
    assert config.index("logdir /var/log/chrony") < config.index("log tracking statistics")


@needs_bash
@pytest.mark.parametrize(
    "mode,kept",
    [
        ("client", ["server 10.20.0.10 iburst minpoll 4 maxpoll 6 prefer", "makestep 0.1 3", "rtcsync"]),
        ("server-local", ["local stratum 8", "allow 10.20.0.0/24", "makestep 1.0 3", "rtcsync"]),
    ],
)
def test_chrony_rerun_renders_the_same_config_with_the_same_options(mode, kept):
    first, second = (chrony_config(run_script(INFRA / "chrony" / "setup.sh", *CHRONY_MODES[mode], "--dry-run").stdout) for _ in range(2))
    assert first == second
    assert all(line in first for line in kept)
    if mode == "server-local":
        assert not [line for line in first if re.match(r"(pool|server|peer|refclock)\b", line) or "orphan" in line]


@needs_bash
@pytest.mark.parametrize("mode", sorted(CHRONY_MODES))
def test_chrony_opens_the_log_folder_in_every_mode_before_enabling(mode):
    result = run_script(INFRA / "chrony" / "setup.sh", *CHRONY_MODES[mode], "--dry-run")
    assert result.returncode == 0, result.stderr
    commands = [line.removeprefix("[dry-run] ") for line in result.stdout.splitlines() if line.startswith("[dry-run] ")]
    step = commands.index("chmod 0755 /var/log/chrony (only when its mode is not 0755)")
    assert commands.index("systemctl restart chrony") < step < commands.index("systemctl enable --now chrony")


def open_log_dir(directory):
    text = (INFRA / "chrony" / "setup.sh").read_text(encoding="utf-8")
    function = re.search(r"^open_log_dir\(\) \{\n.*?^\}\n", text, re.S | re.M).group(0)
    script = "set -euo pipefail\nid() { return 1; }\n" + function + 'open_log_dir "$1"'
    return subprocess.run([BASH, "-c", script, "bash", posix(directory)], capture_output=True, text=True)


@needs_bash
@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="needs POSIX file modes")
def test_chrony_log_folder_is_opened_once_and_kept(tmp_path):
    directory = tmp_path / "chrony"
    directory.mkdir()
    directory.chmod(0o750)
    first = open_log_dir(directory)
    assert first.returncode == 0, first.stderr
    assert directory.stat().st_mode & 0o777 == 0o755
    assert "mode set to 0755" in first.stdout
    second = open_log_dir(directory)
    assert second.returncode == 0, second.stderr
    assert "mode 0755 unchanged" in second.stdout
    assert directory.stat().st_mode & 0o777 == 0o755


@needs_bash
@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="needs POSIX file modes")
def test_chrony_missing_log_folder_is_created_open(tmp_path):
    directory = tmp_path / "chrony"
    result = open_log_dir(directory)
    assert result.returncode == 0, result.stderr
    assert directory.is_dir() and directory.stat().st_mode & 0o777 == 0o755
    assert "created with mode 0755" in result.stdout


def test_chrony_setup_only_disables_timesyncd():
    text = (INFRA / "chrony" / "setup.sh").read_text(encoding="utf-8")
    assert "timedatectl" not in text
    disables = re.findall(r"systemctl\s+(?:disable|stop|mask|kill)\b.*", text)
    assert disables and all("systemd-timesyncd" in line for line in disables)


@needs_bash
def test_edge_new_dry_run_for_a_high_index():
    result = run_script(INFRA / "edge-new.sh", "37", "--dry-run", "--apply")
    assert result.returncode == 0, result.stderr
    assert "MGMT_IP=10.20.0.57" in result.stdout and "FIELD_IP=10.10.1.47" in result.stdout
    assert "would set hostname edge37" in result.stdout


@needs_bash
def test_edge_new_outside_the_subnet_fails():
    assert run_script(INFRA / "edge-new.sh", "235", "--dry-run").returncode == 2


@needs_bash
def test_edge_new_writes_only_to_out(tmp_path):
    result = run_script(INFRA / "edge-new.sh", "4", "--out", posix(tmp_path))
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "edge4" / "edge.env").is_file()


def test_no_script_or_stack_names_a_fixed_edge():
    pattern = re.compile(r"edge[0-9]+")
    for path in [*SCRIPTS, COMPOSE / "placement.tsv", *COMPOSE.glob("*/docker-compose.yml"), COMPOSE / "Makefile"]:
        assert not pattern.search(path.read_text(encoding="utf-8").replace("edge[0-9]", "")), path


def test_no_secrets_or_keys_in_the_folder():
    for path in INFRA.rglob("*"):
        if path.is_file() and ".venv" not in path.parts:
            assert path.suffix not in (".key", ".crt", ".pem"), path
            assert path.name != ".env", path


def test_access_only_has_examples():
    names = {path.name for path in (INFRA / "access").iterdir()}
    assert names == {"setup-access.sh", "add-peer.sh", "gen-client-key.sh", "forward-hub.sh", "wg0.conf.example", "client.conf.example", "hub.conf.example"}
    client = (INFRA / "access" / "client.conf.example").read_text(encoding="utf-8")
    assert re.search(r"^PrivateKey =\s*$", client, re.M)
    assert re.search(r"^PublicKey =\s*$", client, re.M)
    assert "AllowedIPs = 10.20.0.0/24, 10.30.0.0/24" in client
    server = (INFRA / "access" / "wg0.conf.example").read_text(encoding="utf-8")
    assert "PrivateKey" not in server.replace("private-key", "")


@needs_bash
def test_access_setup_dry_run_is_role_independent():
    result = run_script(INFRA / "access" / "setup-access.sh", "--mgmt-if", "ens160", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "10.30.0.1/24" in result.stdout
    assert "-s 10.30.0.0/24 -o ens160 -j MASQUERADE" in result.stdout
    assert "ListenPort = 51820" in result.stdout
    assert "ufw route allow in on wg0 out on ens160" in result.stdout
    assert "role" not in (INFRA / "access" / "setup-access.sh").read_text(encoding="utf-8").replace("ACCESS_ROLE", "")


@needs_bash
@pytest.mark.parametrize("args", [
    ["laptop", "notakey", "10.30.0.2"],
    ["laptop", "A" * 43 + "=", "10.30.0.1"],
    ["laptop", "A" * 43 + "=", "10.20.0.2"],
    ["bad name", "A" * 43 + "=", "10.30.0.2"],
])
def test_add_peer_validates(args):
    assert run_script(INFRA / "access" / "add-peer.sh", *args, "--dry-run").returncode == 2


@needs_bash
def test_add_peer_is_idempotent(tmp_path):
    config = tmp_path / "wg0.conf"
    config.write_text("[Interface]\nListenPort = 51820\n")
    key = "B" * 43 + "="
    args = ["laptop", key, "10.30.0.2", "--wg-dir", posix(tmp_path), "--no-live"]
    assert run_script(INFRA / "access" / "add-peer.sh", *args).returncode == 0
    assert run_script(INFRA / "access" / "add-peer.sh", *args).returncode == 0
    assert config.read_text().count("[Peer]") == 1
    other = run_script(INFRA / "access" / "add-peer.sh", "phone", "C" * 43 + "=", "10.30.0.2", "--wg-dir", posix(tmp_path), "--no-live")
    assert other.returncode == 1


@needs_bash
def test_client_key_stays_on_the_client(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    fake_tool(tools, "wg", body='[ "$1" = genkey ] && echo PRIVATEKEYVALUE; [ "$1" = pubkey ] && cat >/dev/null && echo PUBLICKEYVALUE')
    out = tmp_path / "keys"
    result = run_script(INFRA / "access" / "gen-client-key.sh", "laptop", "--dir", posix(out), env=path_env(posix(tools)))
    assert result.returncode == 0, result.stderr
    assert "PUBLICKEYVALUE" in result.stdout
    assert "PRIVATEKEYVALUE" not in result.stdout
    assert (out / "laptop.key").read_text().strip() == "PRIVATEKEYVALUE"
    assert run_script(INFRA / "access" / "gen-client-key.sh", "laptop", "--dir", posix(out), env=path_env(posix(tools))).returncode == 1


@needs_bash
def test_makefile_targets_take_vm():
    text = (COMPOSE / "Makefile").read_text(encoding="utf-8")
    for target in ("up", "down", "logs", "ps", "metrics-up"):
        assert re.search(rf"^{target}:", text, re.M), target
    assert "$(if $(VM),--vm $(VM))" in text
    if shutil.which("make"):
        result = subprocess.run(["make", "-n", "-C", str(COMPOSE), "up", "VM=fog"], capture_output=True, text=True)
        assert "--vm fog up -d" in result.stdout
