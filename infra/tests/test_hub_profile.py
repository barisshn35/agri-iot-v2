import shutil

import pytest
import yaml

from conftest import COMPOSE, fake_tool, needs_bash, path_env, posix, run_script

OVERRIDE = COMPOSE / "hub" / "docker-compose.constrained.yml"


@pytest.fixture
def tools(tmp_path):
    directory = tmp_path / "tools"
    directory.mkdir()
    fake_tool(directory, "docker")
    return directory


def test_constrained_limits_the_fog_services_only():
    override = yaml.safe_load(OVERRIDE.read_text(encoding="utf-8"))
    base = yaml.safe_load((COMPOSE / "hub" / "docker-compose.yml").read_text(encoding="utf-8"))
    assert set(override) == {"services"}
    assert set(override["services"]) == {"mosquitto", "gateway", "decision", "nodewatch"}
    assert set(override["services"]) <= set(base["services"])
    for service in override["services"].values():
        assert service == {"cpus": 0.5, "mem_limit": "512m"}


@needs_bash
def test_wrapper_adds_the_override_only_for_the_constrained_hub(compose_copy, tools):
    shutil.copy(OVERRIDE, compose_copy / "hub" / OVERRIDE.name)
    env = path_env(posix(tools))
    plain = run_script(compose_copy / "compose.sh", "--dry-run", "--vm", "hub", "ps", env=env)
    assert plain.returncode == 0, plain.stderr
    assert "docker-compose.constrained.yml" not in plain.stdout
    (compose_copy / "hub" / "profile.env").write_text("HUB_PROFILE=constrained\n", encoding="utf-8", newline="\n")
    constrained = run_script(compose_copy / "compose.sh", "--dry-run", "--vm", "hub", "ps", env=env)
    files = [part for part in constrained.stdout.split(" -f ")[1:]]
    assert files[-1].split()[0].endswith("/hub/docker-compose.constrained.yml")
    (compose_copy / "hub" / "profile.env").write_text("HUB_PROFILE=full\n", encoding="utf-8", newline="\n")
    assert "constrained" not in run_script(compose_copy / "compose.sh", "--dry-run", "--vm", "hub", "ps", env=env).stdout
    (compose_copy / "fog" / "profile.env").write_text("HUB_PROFILE=constrained\n", encoding="utf-8", newline="\n")
    assert "constrained" not in run_script(compose_copy / "compose.sh", "--dry-run", "--vm", "fog", "ps", env=env).stdout


def test_profile_file_is_ignored_by_git():
    text = (COMPOSE.parent / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "compose/*/profile.env" in text
