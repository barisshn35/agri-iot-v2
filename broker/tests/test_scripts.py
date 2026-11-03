import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import mosq_users
from mqttmodel import Acl, BASE

SCRIPTS = sorted(BASE.glob("*.sh"))


def find_bash():
    if os.name != "nt":
        return shutil.which("bash")
    candidates = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe", shutil.which("bash")]
    for candidate in candidates:
        if candidate and os.path.exists(candidate) and "system32" not in str(candidate).lower():
            return str(candidate)
    return None


BASH = find_bash()
needs_bash = pytest.mark.skipif(not BASH, reason="bash not available")


def openssl_available():
    return BASH and subprocess.run([BASH, "-c", "command -v openssl"], capture_output=True).returncode == 0


needs_openssl = pytest.mark.skipif(not openssl_available(), reason="openssl not available in bash")


def run(script, *args, stdin=None):
    env = {**os.environ, "PYTHON": sys.executable}
    path = str(BASE / script).replace("\\", "/")
    return subprocess.run([BASH, path, *args], input=stdin, capture_output=True, text=True, env=env, timeout=120)


def test_expected_scripts_exist():
    assert {path.name for path in SCRIPTS} >= {"gen-ca.sh", "gen-server-cert.sh", "add-user.sh"}


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_lf_shebang_strict_mode(path):
    data = path.read_bytes()
    assert data.startswith(b"#!/usr/bin/env bash\n")
    assert b"\r" not in data
    assert b"set -euo pipefail" in data


@needs_bash
@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_bash_syntax(path):
    result = subprocess.run([BASH, "-n", str(path).replace("\\", "/")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@needs_bash
def test_gen_ca_dry_run_writes_nothing(tmp_path):
    out = tmp_path / "ca"
    result = run("gen-ca.sh", "--out", out.as_posix(), "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "would create" in result.stdout
    assert not out.exists()


@needs_bash
@pytest.mark.parametrize("args", [["--days", "x"], ["--key-type", "dsa"], ["--bogus"]])
def test_gen_ca_rejects_bad_arguments(args):
    assert run("gen-ca.sh", *args, "--dry-run").returncode == 2


@needs_bash
def test_server_cert_dry_run_lists_container_name_and_addresses(tmp_path):
    result = run("gen-server-cert.sh", "cloud", "--san", "203.0.113.7", "--ca-dir", tmp_path.as_posix(), "--out-dir", tmp_path.as_posix(), "--dry-run")
    assert result.returncode == 0, result.stderr
    for entry in ("IP:10.10.3.1", "IP:10.20.0.11", "DNS:mosquitto", "IP:203.0.113.7"):
        assert entry in result.stdout


@needs_bash
def test_server_cert_warns_without_public_name(tmp_path):
    result = run("gen-server-cert.sh", "cloud", "--ca-dir", tmp_path.as_posix(), "--dry-run")
    assert result.returncode == 0
    assert "public NSX DNAT" in result.stderr


@needs_bash
def test_hub_cert_lists_field_address():
    result = run("gen-server-cert.sh", "hub", "--dry-run")
    assert "IP:192.168.50.1" in result.stdout and "DNS:mosquitto" in result.stdout


@needs_bash
def test_hub_cert_for_the_firmware_lists_the_name_and_the_address_once():
    result = run("gen-server-cert.sh", "hub", "--san", "hub.agri-field", "--san", "192.168.50.1", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("DNS:hub.agri-field") == 1
    assert result.stdout.count("IP:192.168.50.1") == 1


def test_field_documents_give_the_hub_certificate_names():
    command = "gen-server-cert.sh hub --san hub.agri-field --san 192.168.50.1"
    assert command in (BASE / "README.md").read_text(encoding="utf-8")
    assert command in (BASE.parent / "docs" / "field-system.md").read_text(encoding="utf-8")


@needs_bash
@pytest.mark.parametrize("args", [[], ["fog"], ["moon"], ["cloud", "--san", "bad name!"], ["cloud", "--days", "0"], ["cloud", "--bogus"]])
def test_server_cert_rejects_bad_arguments(args):
    assert run("gen-server-cert.sh", *args, "--dry-run").returncode == 2


@needs_bash
def test_add_user_dry_run_reads_no_password_and_writes_nothing(tmp_path):
    result = run("add-user.sh", "fog", "edge3", "edge-vm", "--secrets-dir", tmp_path.as_posix(), "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "would add edge3" in result.stdout
    assert list(tmp_path.iterdir()) == []


@needs_bash
@pytest.mark.parametrize("args", [
    [],
    ["fog", "edge3"],
    ["moon", "edge3", "edge-vm"],
    ["fog", "edge3", "router"],
    ["fog", "gateway-1", "edge-vm"],
    ["fog", "a/b", "monitor"],
    ["fog", "a+b", "monitor"],
    ["fog", "edge3", "edge-vm", "--bogus"],
])
def test_add_user_rejects_bad_arguments(args):
    assert run("add-user.sh", *args, "--dry-run").returncode == 2


@needs_bash
def test_add_user_lists_roles():
    result = run("add-user.sh", "--roles", "cloud")
    assert result.returncode == 0
    assert {"device", "edge-vm", "gateway", "decision", "monitor", "router", "hub"} <= set(result.stdout.split())


@needs_bash
def test_add_user_writes_password_file_and_acl(tmp_path):
    secret = "correct-horse-battery"
    result = run("add-user.sh", "cloud", "router", "router", "--secrets-dir", tmp_path.as_posix(), stdin=secret + "\n")
    assert result.returncode == 0, result.stderr
    passwd = (tmp_path / "passwd").read_text()
    assert secret not in passwd and secret not in result.stdout
    assert mosq_users.verify_password(passwd.strip().split(":", 1)[1], secret)
    acl = Acl.parse((tmp_path / "acl").read_text())
    assert acl.can_publish("router", "agri/status/router")


@needs_bash
def test_add_user_refuses_short_password(tmp_path):
    result = run("add-user.sh", "cloud", "router", "router", "--secrets-dir", tmp_path.as_posix(), stdin="short\n")
    assert result.returncode == 2
    assert not (tmp_path / "passwd").exists()


def test_add_replace_and_remove_is_idempotent(tmp_path):
    mosq_users.add_user("fog", "edge1", "edge-vm", "long-enough-password", tmp_path)
    mosq_users.add_user("fog", "edge1", "edge-vm", "another-long-password", tmp_path)
    assert len((tmp_path / "passwd").read_text().splitlines()) == 1
    assert mosq_users.remove_user("fog", "edge1", tmp_path) is True
    assert mosq_users.remove_user("fog", "edge1", tmp_path) is False
    assert (tmp_path / "acl").read_text() == ""


def test_password_hash_matches_the_mosquitto_format():
    encoded = mosq_users.hash_password("secret-secret", salt=b"0" * 12)
    assert encoded.startswith("$7$101$")
    assert mosq_users.verify_password(encoded, "secret-secret")
    assert not mosq_users.verify_password(encoded, "other")


@needs_bash
@needs_openssl
def test_certificates_chain_and_list_the_addresses(tmp_path):
    ca = tmp_path / "ca"
    certs = tmp_path / "certs"
    first = run("gen-ca.sh", "--out", ca.as_posix())
    assert first.returncode == 0, first.stderr
    assert run("gen-ca.sh", "--out", ca.as_posix()).returncode == 1
    second = run("gen-server-cert.sh", "cloud", "--san", "203.0.113.7", "--ca-dir", ca.as_posix(), "--out-dir", certs.as_posix())
    assert second.returncode == 0, second.stderr
    for name in ("server.crt", "server.key", "ca.crt"):
        assert (certs / name).is_file()
    assert "mosquitto" in second.stdout and "203.0.113.7" in second.stdout


def test_no_private_material_in_the_folder():
    for path in BASE.rglob("*"):
        if path.is_file() and ".venv" not in path.parts and "secrets" not in path.parts:
            assert path.suffix not in (".key", ".crt", ".pem"), path
