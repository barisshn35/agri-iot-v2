import re

import pytest
import yaml

from conftest import COMPOSE, REPO, fake_tool, needs_bash, path_env, posix, read_env_file, run_script


def table_rows():
    rows = {}
    for line in (COMPOSE / "placement.tsv").read_text(encoding="utf-8").splitlines():
        placement, vm, services = line.split("\t")
        rows[(placement, vm)] = services.split()
    return rows


def test_table_has_no_comments_and_three_columns():
    data = (COMPOSE / "placement.tsv").read_bytes()
    assert b"\r" not in data and b"#" not in data
    for line in data.decode().splitlines():
        assert len(line.split("\t")) == 3


def test_table_matches_the_placement_document():
    text = (REPO / "docs" / "placement.md").read_text(encoding="utf-8")
    rows = table_rows()
    for placement in ("edge", "fog", "cloud"):
        match = re.search(rf"^\| `{placement}` \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", text, re.M)
        for vm, cell in zip(("edge", "fog", "cloud"), match.groups()):
            assert rows[(placement, vm)] == [item.strip() for item in cell.split(",")], (placement, vm)


def test_hub_rows_are_the_fog_stack_with_nodewatch():
    rows = table_rows()
    assert rows[("fog", "hub")] == [*rows[("fog", "fog")], "nodewatch"]
    assert rows[("cloud", "hub")] == [*rows[("cloud", "fog")], "nodewatch"]
    assert "decision" not in rows[("edge", "hub")]


def test_table_services_exist_in_the_stacks():
    for (placement, vm), services in table_rows().items():
        stack = yaml.safe_load((COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8"))
        assert set(services) <= set(stack["services"]), (placement, vm)


@pytest.fixture
def tools(tmp_path):
    directory = tmp_path / "tools"
    directory.mkdir()
    fake_tool(directory, "docker")
    return directory


def switch(compose_copy, tools, *args):
    env = {**path_env(posix(tools)), "AGRI_EDGE_ENV": posix(tools / "edge.env")}
    return run_script(compose_copy / "switch-placement.sh", *args, env=env)


def calls(tools):
    log = tools / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


@needs_bash
@pytest.mark.parametrize("placement,vm,up,down", [
    ("edge", "edge", "vsensors gateway decision", ""),
    ("fog", "edge", "vsensors", "gateway decision"),
    ("cloud", "edge", "vsensors", "gateway decision"),
    ("edge", "fog", "mosquitto", "gateway decision"),
    ("fog", "fog", "mosquitto gateway decision", ""),
    ("cloud", "fog", "mosquitto gateway", "decision"),
    ("edge", "cloud", "mosquitto", "decision"),
    ("cloud", "cloud", "mosquitto decision", ""),
    ("fog", "hub", "mosquitto gateway decision nodewatch", ""),
])
def test_services_per_placement(compose_copy, tools, placement, vm, up, down):
    result = switch(compose_copy, tools, placement, "--vm", vm)
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    if down:
        assert log[0].endswith(f"rm --stop --force {down}")
        for service in down.split():
            assert f"--profile {service}" in log[0]
        assert "--profile *" not in log[0]
    last = log[-1]
    assert f"{vm}/docker-compose.yml" in last and last.endswith("up -d --remove-orphans")
    for service in up.split():
        if service != "mosquitto":
            assert f"--profile {service}" in last


@needs_bash
def test_placement_env_is_written(compose_copy, tools):
    result = switch(compose_copy, tools, "fog", "--vm", "fog", "--net-profile", "rural", "--metrics", "--gateway-publisher", "direct",
                    "--store-and-forward", "off", "--set", "EXPERIMENT_DEVICES=100", "--set", "RUN_ID=r-1:a")
    assert result.returncode == 0, result.stderr
    env = read_env_file(compose_copy / "fog" / "placement.env")
    assert env == {
        "PLACEMENT": "fog",
        "AGRI_COMPOSE_PROFILES": "gateway,decision,metrics",
        "NET_PROFILE": "rural",
        "GATEWAY_PUBLISHER": "direct",
        "DECISION_STORE_AND_FORWARD": "off",
        "EXPERIMENT_DEVICES": "100",
        "RUN_ID": "r-1:a",
    }
    assert "--profile metrics" in calls(tools)[-1]
    assert "--env-file" in calls(tools)[-1] and "placement.env" in calls(tools)[-1]


@needs_bash
def test_dry_run_changes_nothing(compose_copy, tools):
    result = switch(compose_copy, tools, "cloud", "--vm", "fog", "--reset-state", "--metrics", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert calls(tools) == []
    assert not (compose_copy / "fog" / "placement.env").exists()
    assert "would run: docker compose" in result.stdout
    assert "down --volumes --remove-orphans" in result.stdout
    assert "up -d --remove-orphans" in result.stdout


@needs_bash
def test_reset_state_removes_sessions_and_queues_then_starts(compose_copy, tools):
    result = switch(compose_copy, tools, "fog", "--vm", "fog", "--reset-state")
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    assert log[0].endswith("--profile decision --profile gateway --profile metrics down --volumes --remove-orphans")
    assert log[-1].endswith("up -d --remove-orphans")
    assert not any("labels.csv" in line for line in log)


def stack_profiles(vm):
    stack = yaml.safe_load((COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8"))
    return sorted({profile for service in stack["services"].values() for profile in service.get("profiles", [])})


@needs_bash
@pytest.mark.parametrize("vm", ["edge", "fog", "cloud", "hub"])
def test_all_profiles_are_listed_by_name_not_by_wildcard(compose_copy, tools, vm):
    env = {**path_env(posix(tools)), "AGRI_EDGE_ENV": posix(tools / "edge.env"), "AGRI_ALL_PROFILES": "1"}
    result = run_script(compose_copy / "compose.sh", "--dry-run", "--vm", vm, "stop", env=env)
    assert result.returncode == 0, result.stderr
    line = result.stdout.strip()
    assert "--profile *" not in line
    assert re.findall(r"--profile (\S+)", line) == stack_profiles(vm)
    assert line.endswith(" stop")


ARCHITECTURE = {"vsensors", "gateway", "decision", "nodewatch"}


def reset_then_up(compose_copy, tools, placement, vm):
    (tools / "calls.log").unlink(missing_ok=True)
    reset = switch(compose_copy, tools, placement, "--vm", vm, "--reset-state", "--no-up")
    assert reset.returncode == 0, reset.stderr
    reset_calls = calls(tools)
    (tools / "calls.log").unlink(missing_ok=True)
    up = switch(compose_copy, tools, placement, "--vm", vm, "--metrics", "--no-fleet", "--wait")
    assert up.returncode == 0, up.stderr
    return reset_calls, calls(tools)


def removed_by_name(line):
    services = line.split("rm --stop --force ", 1)[1].split()
    profiles = re.findall(r"--profile (\S+)", line)
    return services, profiles


@needs_bash
@pytest.mark.parametrize("before,after", [("cloud", "fog"), ("edge", "cloud")])
@pytest.mark.parametrize("vm", ["edge", "fog", "cloud"])
def test_reset_removes_every_service_outside_the_next_placement(compose_copy, tools, before, after, vm):
    rows = table_rows()
    reset_then_up(compose_copy, tools, before, vm)
    reset_calls, up_calls = reset_then_up(compose_copy, tools, after, vm)
    stale = [service for service in rows[(before, vm)] if service in ARCHITECTURE and service not in rows[(after, vm)]]
    outside = sorted(ARCHITECTURE & set(rows[(before, vm)] + rows[("edge", vm)] + rows[("fog", vm)] + rows[("cloud", vm)]) - set(rows[(after, vm)]))
    assert "down --volumes --remove-orphans" in reset_calls[0]
    removals = [line for line in reset_calls if "rm --stop --force" in line]
    if outside:
        assert len(removals) == 1
        services, profiles = removed_by_name(removals[0])
        assert sorted(services) == outside
        assert set(stale) <= set(services)
        assert set(services) <= set(profiles)
        assert "*" not in profiles
    else:
        assert removals == []
    start = up_calls[-1]
    assert start.endswith("up -d --remove-orphans --wait --wait-timeout 120")
    started = set(re.findall(r"--profile (\S+)", start)) - {"metrics"}
    assert started == set(rows[(after, vm)]) - {"mosquitto", "vsensors"}
    assert not started & set(stale)


@needs_bash
def test_reset_state_on_edge_clears_old_labels_but_not_the_data_directory(compose_copy, tools):
    result = switch(compose_copy, tools, "edge", "--vm", "edge", "--reset-state", "--no-up")
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    assert "down --volumes" in log[0]
    assert "run --rm --no-deps -T --entrypoint rm vsensors -f /data/labels.csv" in log[1]
    assert len(log) == 2


def test_stack_volumes_hold_only_run_state():
    for vm in ("edge", "fog", "cloud", "hub"):
        stack = yaml.safe_load((COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8"))
        assert set(stack["volumes"]) <= {"mosquitto-data", "gateway-data", "decision-data"}


@needs_bash
def test_no_fleet_keeps_the_sensors_off(compose_copy, tools):
    result = switch(compose_copy, tools, "fog", "--vm", "edge", "--no-fleet")
    assert result.returncode == 0, result.stderr
    assert "rm --stop --force vsensors gateway decision" in calls(tools)[0]
    assert read_env_file(compose_copy / "edge" / "placement.env")["AGRI_COMPOSE_PROFILES"] == ""
    assert "--profile vsensors" not in calls(tools)[-1]


@needs_bash
def test_wait_option(compose_copy, tools):
    assert switch(compose_copy, tools, "fog", "--vm", "fog", "--wait").returncode == 0
    assert calls(tools)[-1].endswith("up -d --remove-orphans --wait --wait-timeout 120")


@needs_bash
def test_compose_wrapper_order_of_env_files(compose_copy, tools):
    (tools / "edge.env").write_text("EDGE_ID=edge9\n")
    (compose_copy / "edge" / ".env").write_text("VSENSORS_MQTT_PASSWORD=\n")
    assert switch(compose_copy, tools, "edge", "--vm", "edge").returncode == 0
    line = calls(tools)[-1]
    assert line.index("edge.env") < line.index("edge/.env") < line.index("placement.env")


@needs_bash
def test_compose_wrapper_warns_about_identity_lines_in_edge_env(compose_copy, tools):
    (tools / "edge.env").write_text("EDGE_ID=edge2\nNODE_ID=edge2\n")
    (compose_copy / "edge" / ".env").write_text("EDGE_ID=edge1\nVSENSORS_MQTT_PASSWORD=\nexport MGMT_IP=10.20.0.21\r\n", newline="")
    env = {**path_env(posix(tools)), "AGRI_EDGE_ENV": posix(tools / "edge.env")}
    result = run_script(compose_copy / "compose.sh", "--dry-run", "--vm", "edge", "ps", env=env)
    assert result.returncode == 0, result.stderr
    assert "sets EDGE_ID MGMT_IP;" in result.stderr
    assert "overrides the identity" in result.stderr


@needs_bash
@pytest.mark.parametrize("vm,text", [("edge", "VSENSORS_MQTT_PASSWORD=\n"), ("fog", "MGMT_IP=10.20.0.12\n")])
def test_compose_wrapper_is_quiet_without_identity_lines_on_edge(compose_copy, tools, vm, text):
    (tools / "edge.env").write_text("EDGE_ID=edge2\n")
    (compose_copy / vm / ".env").write_text(text)
    env = {**path_env(posix(tools)), "AGRI_EDGE_ENV": posix(tools / "edge.env")}
    result = run_script(compose_copy / "compose.sh", "--dry-run", "--vm", vm, "ps", env=env)
    assert result.returncode == 0, result.stderr
    assert "identity" not in result.stderr


@needs_bash
def test_role_comes_from_the_host_name_variable(compose_copy, tools):
    env = {**path_env(posix(tools)), "AGRI_VM": "edge12", "AGRI_EDGE_ENV": posix(tools / "edge.env")}
    result = run_script(compose_copy / "switch-placement.sh", "fog", "--no-up", env=env)
    assert result.returncode == 0, result.stderr
    assert "edge -> PLACEMENT=fog" in result.stdout


@needs_bash
@pytest.mark.parametrize("args", [
    [],
    ["moon", "--vm", "fog"],
    ["fog", "--vm", "moon"],
    ["fog", "edge", "--vm", "fog"],
    ["fog", "--vm", "fog", "--net-profile", "great"],
    ["fog", "--vm", "fog", "--gateway-publisher", "x"],
    ["fog", "--vm", "fog", "--store-and-forward", "maybe"],
    ["fog", "--vm", "fog", "--set", "PATH=/bin"],
    ["fog", "--vm", "fog", "--set", "DEVICES"],
    ["fog", "--vm", "fog", "--set", "RUN_ID=a b"],
    ["fog", "--vm", "fog", "--set", "RUN_ID=$(id)"],
    ["fog", "--vm", "fog", "--bogus"],
])
def test_argument_validation(compose_copy, tools, args):
    result = switch(compose_copy, tools, *args, "--dry-run")
    assert result.returncode == 2, (args, result.stdout)
    assert calls(tools) == []
