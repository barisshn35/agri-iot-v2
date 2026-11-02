from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import EXPERIMENTS, Rig, base_env_data

from agri_exp.cli import main
from agri_exp.envconfig import EnvError, build_env, load_env

THREE_DAYS_SEVEN_HOURS = 3 * 86400 + 7 * 3600
TWO_HOURS = 2 * 3600
PILOT = str(EXPERIMENTS / "matrices" / "pilot.yml")
FULL = str(EXPERIMENTS / "matrices" / "full.yml")
EXAMPLE = str(EXPERIMENTS / "env.example.yml")


def dry_run(matrix, *extra, data=None):
    lines = []
    code = main([matrix, "--dry-run", "--env", EXAMPLE, "--data", str(data), *extra], out=lines.append)
    return code, lines


def value(lines, key):
    return next(line.split(": ", 1)[1] for line in lines if line.startswith(f"{key}: "))


def write_env(tmp_path, edges=2):
    data = base_env_data(tmp_path, edges)
    path = tmp_path / "env.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_full_dry_run_prints_counts_and_duration_near_three_days_seven_hours(tmp_path):
    code, lines = dry_run(FULL, data=tmp_path / "d")
    assert code == 0
    assert value(lines, "runs") == "324"
    assert value(lines, "conditions") == "108"
    assert value(lines, "estimated_total") == "3 d 6 h 0 min"
    total = int(value(lines, "estimated_total_s"))
    assert total == 280800
    assert abs(total - THREE_DAYS_SEVEN_HOURS) <= TWO_HOURS


def test_pilot_dry_run_prints_ten_runs_and_about_forty_minutes(tmp_path):
    code, lines = dry_run(PILOT, data=tmp_path / "d")
    assert code == 0
    assert value(lines, "runs") == "10"
    assert value(lines, "conditions") == "10"
    assert 35 * 60 <= int(value(lines, "estimated_total_s")) <= 50 * 60


def test_dry_run_writes_nothing_and_never_jumps(tmp_path):
    target = tmp_path / "d"
    code, lines = dry_run(PILOT, "--detail", "all", data=target)
    assert code == 0
    assert not target.exists()
    text = "\n".join(lines)
    assert "switch-placement.sh" in text
    assert "ssh_jump" not in text
    assert " -J " not in text
    assert "sudo -n /opt/agri-router/outage.sh 30 link" in text
    assert "wan-profile.sh clear" in text


def test_dry_run_follows_inventory_edge_count(tmp_path):
    env_path = write_env(tmp_path, edges=4)
    lines = []
    assert main([PILOT, "--dry-run", "--env", str(env_path), "--data", str(tmp_path / "d")], out=lines.append) == 0
    text = "\n".join(lines)
    assert "[edge4 10.20.0.24]" in text
    assert "edge5" not in text


def test_too_many_edges_for_the_smallest_run(tmp_path):
    env_path = write_env(tmp_path, edges=11)
    lines = []
    assert main([PILOT, "--dry-run", "--env", str(env_path), "--data", str(tmp_path / "d")], out=lines.append) == 2
    assert "cannot be split" in lines[-1]


def test_list_prints_plan_and_seeds(tmp_path):
    lines = []
    assert main([PILOT, "--list"], out=lines.append) == 0
    assert len([line for line in lines if " seed " in line and not line.startswith("matrix")]) == 10


def test_bad_matrix_and_env_exit_2(tmp_path):
    lines = []
    assert main([str(tmp_path / "missing.yml")], out=lines.append) == 2
    assert main([PILOT, "--env", str(tmp_path / "missing.yml")], out=lines.append) == 2


def test_missing_broker_password_refuses_to_start(tmp_path):
    env_path = write_env(tmp_path)
    lines = []
    assert main([PILOT, "--env", str(env_path), "--data", str(tmp_path / "d"), "--yes"], out=lines.append) == 2
    assert "no password" in lines[-1]
    assert not (tmp_path / "d").exists()


def run_campaign(rig, tmp_path, *extra, prompt=input):
    env_path = write_env(tmp_path)
    lines = []
    from agri_exp.capture import BrokerCapture
    from agri_exp.prom import Prometheus

    code = main(
        [PILOT, "--env", str(env_path), "--data", str(tmp_path / "d"), *extra],
        out=lines.append,
        prompt=prompt,
        executor_factory=lambda env: rig.testbed,
        capture_factory=lambda env: BrokerCapture(env, client_factory=rig.client_factory, clock=rig.testbed.clock.now, connect_wait_s=0, log=lines.append),
        prometheus_factory=lambda env: Prometheus(env.prometheus_url, get=rig.testbed.http_get, attempts=1),
        clock=rig.testbed.clock,
    )
    return code, lines


def test_whole_pilot_on_fakes_then_resume(tmp_path):
    rig = Rig(tmp_path)
    code, _ = run_campaign(rig, tmp_path, "--yes", "--limit", "3")
    assert code == 0
    campaign = tmp_path / "d" / "pilot"
    state = json.loads((campaign / "state.json").read_text(encoding="utf-8"))
    assert len(state["plan"]) == 10
    assert len(state["runs"]) == 3
    assert json.loads((campaign / "campaign.json").read_text(encoding="utf-8"))["edges"] == ["edge1", "edge2"]
    code, lines = run_campaign(rig, tmp_path, "--yes")
    assert code == 0
    assert any(line.startswith("resume:") for line in lines)
    assert value(lines, "runs") == "7"
    state = json.loads((campaign / "state.json").read_text(encoding="utf-8"))
    assert {run["status"] for run in state["runs"].values()} == {"ok"}
    assert len(state["runs"]) == 10
    code, lines = run_campaign(rig, tmp_path, "--yes")
    assert code == 0
    assert "nothing to run" in lines
    off_runs = [run_id for run_id in state["plan"] if "sf0" in run_id]
    assert len(off_runs) == 2
    for run_id in off_runs:
        meta = json.loads((campaign / run_id / "meta.json").read_text(encoding="utf-8"))
        assert meta["store_forward_check"]["expected"] == "off" and meta["store_forward_check"]["ok"]
    dry = []
    assert main([PILOT, "--dry-run", "--env", EXAMPLE, "--data", str(tmp_path / "d")], out=dry.append) == 0
    assert "nothing to run" in dry


def test_interrupt_returns_130_and_next_start_runs_it_again(tmp_path):
    rig = Rig(tmp_path)
    rig.testbed.interrupt_on = "up -d vsensors"
    code, _ = run_campaign(rig, tmp_path, "--yes")
    assert code == 130
    state = json.loads((tmp_path / "d" / "pilot" / "state.json").read_text(encoding="utf-8"))
    assert [run["status"] for run in state["runs"].values()] == ["interrupted"]
    code, lines = run_campaign(rig, tmp_path, "--yes", "--limit", "1")
    assert code == 0
    assert value(lines, "runs") == "1"


def test_confirmation_is_required_without_yes(tmp_path):
    rig = Rig(tmp_path)
    code, lines = run_campaign(rig, tmp_path, prompt=lambda text: "n")
    assert code == 1
    assert "cancelled" in lines
    assert rig.testbed.log == []


def test_only_rejects_unknown_run(tmp_path):
    rig = Rig(tmp_path)
    code, lines = run_campaign(rig, tmp_path, "--yes", "--only", "nope")
    assert code == 2


def test_example_env_loads_with_inventory_addresses():
    env = load_env(EXAMPLE)
    assert env.edges == ("edge1", "edge2")
    assert env.host_of("edge2") == "10.20.0.22"
    assert env.brokers["fog"].host == "10.20.0.12"
    assert env.brokers["fog"].port == 1884
    assert env.brokers["fog"].tls is False
    assert env.brokers["cloud"].host == "10.20.0.11"
    assert env.brokers["cloud"].port == 8883
    assert env.brokers["cloud"].tls is True
    assert env.brokers["cloud"].user == "orchestrator"
    assert env.prometheus_url == "http://127.0.0.1:9090"
    assert env.brokers["fog"].settings().client_id == "orchestrator-fog"


@pytest.mark.parametrize(
    "patch",
    [
        {"ssh_jump": "agri@10.20.0.5"},
        {"ssh": {"jump": "agri@10.20.0.5"}},
        {"brokers": {"fog": {"password": "secret"}}},
        {"prometheus": {"mode": "ssh"}},
    ],
)
def test_env_rejects_unknown_keys_and_inline_passwords(tmp_path, patch):
    data = {**base_env_data(tmp_path), **patch}
    with pytest.raises(EnvError):
        build_env(data)


def test_env_needs_an_edge(tmp_path):
    with pytest.raises(EnvError):
        build_env(base_env_data(tmp_path, edges=0))


def test_broker_password_is_read_from_its_file(tmp_path):
    secret = tmp_path / "fog.pass"
    secret.write_text("value-from-file\n", encoding="utf-8")
    data = base_env_data(tmp_path)
    data["brokers"]["fog"]["password_file"] = str(secret)
    env = build_env(data)
    assert env.brokers["fog"].settings().password == "value-from-file"
    assert env.missing_broker_secrets() == ["cloud: no password in password_file"]


def test_run_py_works_as_a_script_without_python_path(tmp_path):
    clean = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, str(EXPERIMENTS / "run.py"), PILOT, "--dry-run", "--detail", "0", "--env", EXAMPLE, "--data", str(tmp_path / "d")],
        cwd=tmp_path,
        env=clean,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert "runs: 10" in done.stdout


def test_no_jump_setting_anywhere_in_the_package():
    for path in [*Path(EXPERIMENTS / "agri_exp").glob("*.py"), EXPERIMENTS / "env.example.yml"]:
        text = path.read_text(encoding="utf-8")
        assert "ssh_jump" not in text
        assert '"-J"' not in text
