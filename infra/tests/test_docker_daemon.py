import json
import re

import pytest

from agri_infra import docker_daemon
from conftest import INFRA, needs_bash, run_script

LIVE = {
    "log-driver": "json-file",
    "log-opts": {"max-size": "10m", "max-file": "3"},
    "features": {"containerd-snapshotter": False},
}


def run(path, *extra, capsys):
    code = docker_daemon.main(["--path", str(path), *extra])
    return code, capsys.readouterr()


def test_missing_file_gets_logging_and_the_classic_image_store(tmp_path, capsys):
    path = tmp_path / "docker" / "daemon.json"
    code, out = run(path, capsys=capsys)
    assert code == 0 and out.out.startswith("writing:")
    assert json.loads(path.read_text(encoding="utf-8")) == LIVE


def test_existing_keys_are_kept(tmp_path, capsys):
    path = tmp_path / "daemon.json"
    path.write_text(json.dumps({
        "log-driver": "json-file",
        "log-opts": {"max-size": "50m"},
        "registry-mirrors": ["https://mirror.example"],
        "features": {"buildkit": True, "containerd-snapshotter": True},
    }), encoding="utf-8")
    assert run(path, capsys=capsys)[0] == 0
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["registry-mirrors"] == ["https://mirror.example"]
    assert data["log-opts"] == {"max-size": "50m", "max-file": "3"}
    assert data["features"] == {"buildkit": True, "containerd-snapshotter": False}


def test_the_live_file_is_left_alone(tmp_path, capsys):
    path = tmp_path / "daemon.json"
    text = json.dumps(LIVE, indent=4)
    path.write_text(text, encoding="utf-8")
    code, out = run(path, capsys=capsys)
    assert code == 0 and out.out.startswith("unchanged:")
    assert path.read_text(encoding="utf-8") == text


def test_second_run_changes_nothing(tmp_path, capsys):
    path = tmp_path / "daemon.json"
    run(path, capsys=capsys)
    before = path.read_bytes()
    code, out = run(path, capsys=capsys)
    assert code == 0 and out.out.startswith("unchanged:")
    assert path.read_bytes() == before


def test_other_log_driver_gets_no_json_file_options(tmp_path, capsys):
    path = tmp_path / "daemon.json"
    path.write_text('{"log-driver": "journald"}', encoding="utf-8")
    run(path, capsys=capsys)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"log-driver": "journald", "features": {"containerd-snapshotter": False}}


def test_dry_run_writes_nothing(tmp_path, capsys):
    path = tmp_path / "daemon.json"
    code, out = run(path, "--dry-run", capsys=capsys)
    assert code == 0 and not path.exists()
    assert '"containerd-snapshotter": false' in out.out


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"features": "on"}', '{"log-opts": "x"}'])
def test_bad_files_stop_with_an_error(tmp_path, capsys, text):
    path = tmp_path / "daemon.json"
    path.write_text(text, encoding="utf-8")
    code, out = run(path, capsys=capsys)
    assert code == 1 and "error:" in out.err
    assert path.read_text(encoding="utf-8") == text


@needs_bash
def test_prepare_merges_daemon_json_and_restarts_docker(tmp_path):
    result = run_script(INFRA / "template" / "prepare.sh", "--ntp-server", "10.20.0.10", "--mgmt-cidr", "10.20.0.0/24", "--dry-run", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert re.search(r"writing: .*/etc/docker/daemon\.json \(dry-run\)", result.stdout)
    assert '"containerd-snapshotter": false' in result.stdout
    assert '"log-driver": "json-file"' in result.stdout
    assert "[dry-run] systemctl restart docker" in result.stdout
    assert "keeping existing /etc/docker/daemon.json" not in result.stdout


SAME_CONTENT_OTHER_LAYOUT = (
    '{"features":{"containerd-snapshotter":false},\n'
    '        "log-opts": {"max-file": "3",   "max-size": "10m"},\n'
    '  "log-driver":"json-file"}'
)


def test_same_content_in_another_layout_is_unchanged(tmp_path, capsys):
    path = tmp_path / "daemon.json"
    path.write_text(SAME_CONTENT_OTHER_LAYOUT, encoding="utf-8")
    code, out = run(path, capsys=capsys)
    assert code == 0 and out.out.startswith("unchanged:")
    assert path.read_text(encoding="utf-8") == SAME_CONTENT_OTHER_LAYOUT


@needs_bash
def test_prepare_does_not_restart_docker_for_the_same_content(tmp_path):
    path = tmp_path / "daemon.json"
    path.write_text(SAME_CONTENT_OTHER_LAYOUT, encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    result = run_script(INFRA / "template" / "prepare.sh", "--ntp-server", "10.20.0.10", "--mgmt-cidr", "10.20.0.0/24", "--dry-run",
                        env={"AGRI_DOCKER_DAEMON_JSON": str(path)}, cwd=work)
    assert result.returncode == 0, result.stderr
    assert "unchanged:" in result.stdout and "daemon.json" in result.stdout
    assert "systemctl restart docker" not in result.stdout
    assert "writing: " + str(path) not in result.stdout
    assert path.read_text(encoding="utf-8") == SAME_CONTENT_OTHER_LAYOUT
