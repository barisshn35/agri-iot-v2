import importlib.util
from pathlib import Path

import pytest

BROKER = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mosq_users", BROKER / "mosq_users.py")
mosq_users = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mosq_users)

PASSWORD = "correct-horse-battery"


def add(directory, user, role, tier="hub"):
    mosq_users.add_user(tier, user, role, PASSWORD, directory)


def users_in(path):
    return {line.split(":", 1)[0] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def test_monitor_lives_only_in_the_listener_files(tmp_path):
    add(tmp_path, "monitor", "monitor")
    add(tmp_path, "n1", "device")
    add(tmp_path, "orchestrator", "monitor")
    assert users_in(tmp_path / "passwd-monitor") == {"monitor"}
    assert users_in(tmp_path / "passwd") == {"n1", "orchestrator"}
    assert "user monitor" in (tmp_path / "acl-monitor").read_text(encoding="utf-8")
    assert "user n1" not in (tmp_path / "acl-monitor").read_text(encoding="utf-8")
    assert "user monitor\n" not in (tmp_path / "acl").read_text(encoding="utf-8")
    assert "user orchestrator" in (tmp_path / "acl").read_text(encoding="utf-8")


def test_monitor_listener_grants_only_reads(tmp_path):
    add(tmp_path, "monitor", "monitor")
    lines = [line for line in (tmp_path / "acl-monitor").read_text(encoding="utf-8").splitlines() if line.startswith("topic")]
    assert lines
    assert all(line.startswith("topic read agri/") for line in lines)


def test_adding_a_user_keeps_the_monitor_password(tmp_path):
    add(tmp_path, "monitor", "monitor")
    before = (tmp_path / "passwd-monitor").read_text(encoding="utf-8")
    add(tmp_path, "n2", "device")
    assert (tmp_path / "passwd-monitor").read_text(encoding="utf-8") == before


def test_both_listener_files_exist_after_any_user(tmp_path):
    add(tmp_path, "n1", "device")
    assert (tmp_path / "passwd-monitor").read_text(encoding="utf-8") == ""
    assert (tmp_path / "acl-monitor").exists()


def test_removing_the_monitor_empties_its_file(tmp_path):
    add(tmp_path, "monitor", "monitor")
    assert mosq_users.remove_user("hub", "monitor", tmp_path) is True
    assert users_in(tmp_path / "passwd-monitor") == set()


def test_user_monitor_cannot_take_another_role_on_the_hub():
    with pytest.raises(ValueError):
        mosq_users.check_user("hub", "monitor", "gateway")


@pytest.mark.parametrize("tier", ["fog", "cloud"])
def test_other_tiers_keep_one_file(tmp_path, tier):
    add(tmp_path, "monitor", "monitor", tier)
    assert users_in(tmp_path / "passwd") == {"monitor"}
    assert not (tmp_path / "passwd-monitor").exists()


def test_compose_maps_the_vpn_port_1883_to_the_monitor_listener():
    text = (BROKER.parent / "infra" / "compose" / "hub" / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"${MGMT_IP:-127.0.0.2}:1883:1884"' in text
