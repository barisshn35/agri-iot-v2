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


ARCHITECTURE = {"vsensors", "gateway", "decision", "nodewatch"}
INFRA = ("mosquitto", "mosquitto-exporter", "cadvisor")


def stack_infra(vm):
    stack = yaml.safe_load((COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8"))
    return [service for service in INFRA if service in stack["services"]]


def stack_profiles(vm):
    stack = yaml.safe_load((COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8"))
    return sorted({profile for service in stack["services"].values() for profile in service.get("profiles", [])})


def named_services(line):
    words = line.split()
    for verb in ("rm", "stop", "up", "run", "down", "start", "restart", "kill"):
        if verb in words:
            rest = words[words.index(verb) + 1:]
            return [word for word in rest if not word.startswith("-") and word not in ("120",)]
    return []


def touches_infra(line):
    if line.startswith("docker volume"):
        return "mosquitto-data" in line
    if " down" in line:
        return True
    words = line.split()
    if "up" in words and "--no-recreate" in words:
        return False
    return bool(set(named_services(line)) & set(INFRA))


@needs_bash
@pytest.mark.parametrize("placement,vm,up,down", [
    ("edge", "edge", "vsensors gateway decision", ""),
    ("fog", "edge", "vsensors", "gateway decision"),
    ("cloud", "edge", "vsensors", "gateway decision"),
    ("edge", "fog", "", "gateway decision"),
    ("fog", "fog", "gateway decision", ""),
    ("cloud", "fog", "gateway", "decision"),
    ("edge", "cloud", "", "decision"),
    ("cloud", "cloud", "decision", ""),
    ("fog", "hub", "gateway decision nodewatch", ""),
])
def test_services_per_placement(compose_copy, tools, placement, vm, up, down):
    result = switch(compose_copy, tools, placement, "--vm", vm)
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    removals = [line for line in log if "rm --stop --force" in line]
    if down:
        assert len(removals) == 1 and removals[0].endswith(f"rm --stop --force {down}")
        for service in down.split():
            assert f"--profile {service}" in removals[0]
    else:
        assert removals == []
    infra_up = [line for line in log if "up -d --no-recreate" in line]
    assert len(infra_up) == 1 and infra_up[0].endswith("up -d --no-recreate " + " ".join(stack_infra(vm)))
    starts = [line for line in log if "up -d --no-deps" in line]
    if up:
        assert len(starts) == 1
        assert sorted(starts[0].split("up -d --no-deps ", 1)[1].split()) == sorted(up.split())
        assert f"{vm}/docker-compose.yml" in starts[0]
        for service in up.split():
            assert f"--profile {service}" in starts[0]
    else:
        assert starts == []
    assert not [line for line in log if touches_infra(line)]


@needs_bash
@pytest.mark.parametrize("vm", ["edge", "fog", "cloud", "hub"])
def test_no_infra_starts_only_architecture_services(compose_copy, tools, vm):
    placement = "fog"
    result = switch(compose_copy, tools, placement, "--vm", vm, "--metrics", "--no-fleet", "--no-infra", "--wait")
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    assert not [line for line in log if set(named_services(line)) & set(INFRA)]
    assert not [line for line in log if "--no-recreate" in line or " down" in line]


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
    assert "rm --stop --force gateway decision" in result.stdout
    assert "would run: docker volume rm -f agri-fog_gateway-data" in result.stdout
    assert "up -d --no-deps gateway" in result.stdout
    assert not [line for line in result.stdout.splitlines() if "would run" in line and " down" in line]


@needs_bash
def test_reset_state_removes_services_and_their_queues_but_not_the_infrastructure(compose_copy, tools):
    result = switch(compose_copy, tools, "fog", "--vm", "fog", "--reset-state")
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    assert log[0].endswith("rm --stop --force gateway decision")
    assert log[1:3] == ["docker volume rm -f agri-fog_gateway-data", "docker volume rm -f agri-fog_decision-data"]
    assert log[-1].endswith("up -d --no-deps gateway decision")
    assert not [line for line in log if touches_infra(line)]
    assert not [line for line in log if "mosquitto-data" in line]
    assert not any("labels.csv" in line for line in log)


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


WILDCARD = re.compile(r"""--profile[ =]+["']?\*|PROFILES=["']?\*|COMPOSE_PROFILES=["']?\*|"--profile",\s*"\*"|profile=\*""")


def test_no_wildcard_profile_is_left_in_code_or_scripts():
    found = []
    for folder in ("infra", "field", "experiments/agri_exp", "router", "monitor/app", "tools"):
        for path in (REPO / folder).rglob("*"):
            if not path.is_file() or path.suffix not in (".sh", ".py", ".yml", ".yaml", ".env", ".example") or ".venv" in path.parts or "tests" in path.parts:
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if WILDCARD.search(line):
                    found.append(f"{path.relative_to(REPO)}:{number}: {line.strip()}")
    assert found == []


def reset_then_up(compose_copy, tools, placement, vm):
    (tools / "calls.log").unlink(missing_ok=True)
    reset = switch(compose_copy, tools, placement, "--vm", vm, "--reset-state", "--no-up")
    assert reset.returncode == 0, reset.stderr
    reset_calls = calls(tools)
    (tools / "calls.log").unlink(missing_ok=True)
    up = switch(compose_copy, tools, placement, "--vm", vm, "--metrics", "--no-fleet", "--no-infra", "--wait")
    assert up.returncode == 0, up.stderr
    return reset_calls, calls(tools)


def removed_by_name(line):
    services = line.split("rm --stop --force ", 1)[1].split()
    profiles = re.findall(r"--profile (\S+)", line)
    return services, profiles


@needs_bash
@pytest.mark.parametrize("before,after", [("cloud", "fog"), ("edge", "cloud")])
@pytest.mark.parametrize("vm", ["edge", "fog", "cloud"])
def test_reset_removes_every_architecture_service_and_starts_only_the_next_placement(compose_copy, tools, before, after, vm):
    rows = table_rows()
    reset_then_up(compose_copy, tools, before, vm)
    reset_calls, up_calls = reset_then_up(compose_copy, tools, after, vm)
    every = sorted(ARCHITECTURE & set(rows[("edge", vm)] + rows[("fog", vm)] + rows[("cloud", vm)]))
    stale = [service for service in rows[(before, vm)] if service in ARCHITECTURE and service not in rows[(after, vm)]]
    removals = [line for line in reset_calls if "rm --stop --force" in line]
    assert len(removals) == 1
    services, profiles = removed_by_name(removals[0])
    assert sorted(services) == every
    assert set(stale) <= set(services)
    assert set(services) <= set(profiles) and "*" not in profiles
    assert not [line for line in reset_calls + up_calls if touches_infra(line)]
    starts = [line for line in up_calls if "up -d --no-deps" in line]
    wanted = [service for service in rows[(after, vm)] if service not in ("mosquitto", "vsensors")]
    if wanted:
        assert len(starts) == 1
        assert starts[0].endswith("up -d --no-deps --wait --wait-timeout 120 " + " ".join(wanted))
    else:
        assert starts == []
    assert not [line for line in up_calls if set(named_services(line)) & set(stale) and "rm" not in line.split()]


@needs_bash
def test_reset_state_on_edge_clears_old_labels_but_not_the_data_directory(compose_copy, tools):
    result = switch(compose_copy, tools, "edge", "--vm", "edge", "--reset-state", "--no-up")
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    assert log[0].endswith("rm --stop --force vsensors gateway decision")
    assert log[1:3] == ["docker volume rm -f agri-edge_gateway-data", "docker volume rm -f agri-edge_decision-data"]
    assert "run --rm --no-deps -T --entrypoint rm vsensors -f /data/labels.csv" in log[3]
    assert len(log) == 4


def test_stack_volumes_hold_only_run_state():
    for vm in ("edge", "fog", "cloud", "hub"):
        stack = yaml.safe_load((COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8"))
        assert set(stack["volumes"]) <= {"mosquitto-data", "gateway-data", "decision-data"}
        for name, value in stack["volumes"].items():
            assert not (value or {}).get("name"), (vm, name)


@needs_bash
def test_no_fleet_keeps_the_sensors_off(compose_copy, tools):
    result = switch(compose_copy, tools, "fog", "--vm", "edge", "--no-fleet")
    assert result.returncode == 0, result.stderr
    assert "rm --stop --force vsensors gateway decision" in calls(tools)[0]
    assert read_env_file(compose_copy / "edge" / "placement.env")["AGRI_COMPOSE_PROFILES"] == ""
    assert not [line for line in calls(tools) if "up -d --no-deps" in line]


@needs_bash
def test_wait_option(compose_copy, tools):
    assert switch(compose_copy, tools, "fog", "--vm", "fog", "--wait").returncode == 0
    log = calls(tools)
    assert [line for line in log if line.endswith("up -d --no-recreate --wait --wait-timeout 120 mosquitto mosquitto-exporter cadvisor")]
    assert log[-1].endswith("up -d --no-deps --wait --wait-timeout 120 gateway decision")


def stop_services(compose_copy, tools, vm, *extra):
    env = {**path_env(posix(tools)), "AGRI_EDGE_ENV": posix(tools / "edge.env")}
    return run_script(compose_copy / "stop-services.sh", "--vm", vm, *extra, env=env)


@needs_bash
@pytest.mark.parametrize("vm,services", [("edge", "vsensors gateway decision"), ("fog", "gateway decision"), ("cloud", "decision"), ("hub", "gateway nodewatch decision")])
def test_stop_services_stops_placement_services_by_name_only(compose_copy, tools, vm, services):
    result = stop_services(compose_copy, tools, vm)
    assert result.returncode == 0, result.stderr
    log = calls(tools)
    assert len(log) == 1
    assert log[0].endswith(f"stop {services}")
    for service in services.split():
        assert f"--profile {service}" in log[0]
    assert not touches_infra(log[0])
    assert "--profile metrics" not in log[0]


@needs_bash
def test_stop_services_dry_run_and_bad_role(compose_copy, tools):
    result = stop_services(compose_copy, tools, "fog", "--dry-run")
    assert result.returncode == 0 and calls(tools) == []
    assert "would run: docker compose" in result.stdout and result.stdout.rstrip().endswith("stop gateway decision")
    assert stop_services(compose_copy, tools, "router").returncode == 2


@needs_bash
@pytest.mark.parametrize("vm", ["edge", "fog", "cloud"])
def test_three_placements_in_a_row_never_touch_the_infrastructure(compose_copy, tools, vm):
    every = []
    for placement in ("cloud", "fog", "edge"):
        reset_calls, up_calls = reset_then_up(compose_copy, tools, placement, vm)
        (tools / "calls.log").unlink(missing_ok=True)
        assert stop_services(compose_copy, tools, vm).returncode == 0
        every += reset_calls + up_calls + calls(tools)
    assert every
    assert not [line for line in every if touches_infra(line)]
    assert not [line for line in every if "AGRI_ALL_PROFILES" in line]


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


def sync_rows():
    rows = {}
    for line in (COMPOSE / "placement-sync.tsv").read_text(encoding="utf-8").splitlines():
        placement, vm, services = line.split("\t")
        rows[(placement, vm)] = services.split()
    return rows


def test_sync_table_adds_only_the_fog_forwarder_in_the_edge_placement():
    data = (COMPOSE / "placement-sync.tsv").read_bytes()
    assert b"\r" not in data and b"#" not in data
    assert sync_rows() == {("edge", "fog"): ["gateway"]}
    assert "gateway" in stack_profiles("fog")


def started(tools):
    starts = [line for line in calls(tools) if "up -d --no-deps" in line]
    return sorted(starts[0].split("up -d --no-deps ", 1)[1].split()) if starts else []


@needs_bash
@pytest.mark.parametrize("placement,vm,sync,up", [
    ("edge", "fog", "on", ["gateway"]),
    ("edge", "fog", "off", []),
    ("edge", "edge", "on", ["decision", "gateway", "vsensors"]),
    ("edge", "cloud", "on", []),
    ("fog", "fog", "on", ["decision", "gateway"]),
    ("cloud", "fog", "on", ["gateway"]),
    ("cloud", "cloud", "on", ["decision"]),
])
def test_upstream_sync_adds_services_only_where_the_table_says(compose_copy, tools, placement, vm, sync, up):
    result = switch(compose_copy, tools, placement, "--vm", vm, "--set", f"UPSTREAM_SYNC={sync}")
    assert result.returncode == 0, result.stderr
    assert started(tools) == up
    assert read_env_file(compose_copy / vm / "placement.env")["UPSTREAM_SYNC"] == sync


@needs_bash
def test_without_upstream_sync_the_edge_placement_still_removes_the_fog_gateway(compose_copy, tools):
    result = switch(compose_copy, tools, "edge", "--vm", "fog")
    assert result.returncode == 0, result.stderr
    removals = [line for line in calls(tools) if "rm --stop --force" in line]
    assert len(removals) == 1 and removals[0].endswith("rm --stop --force gateway decision")
    assert "UPSTREAM_SYNC" not in read_env_file(compose_copy / "fog" / "placement.env")


@needs_bash
@pytest.mark.parametrize("value", ["yes", "ON", ""])
def test_upstream_sync_accepts_only_on_or_off(compose_copy, tools, value):
    result = switch(compose_copy, tools, "edge", "--vm", "fog", "--set", f"UPSTREAM_SYNC={value}", "--dry-run")
    assert result.returncode == 2
    assert "UPSTREAM_SYNC must be on or off" in result.stderr


@needs_bash
def test_anomaly_mode_and_decision_memory_are_kept_in_placement_env(compose_copy, tools):
    result = switch(compose_copy, tools, "edge", "--vm", "edge", "--set", "ANOMALY_MODE=process", "--set", "DECISION_MEM_LIMIT=320m")
    assert result.returncode == 0, result.stderr
    env = read_env_file(compose_copy / "edge" / "placement.env")
    assert env["ANOMALY_MODE"] == "process" and env["DECISION_MEM_LIMIT"] == "320m"


@needs_bash
@pytest.mark.parametrize("setting,message", [
    ("ANOMALY_MODE=fork", "ANOMALY_MODE must be thread or process"),
    ("ANOMALY_MODE=", "ANOMALY_MODE must be thread or process"),
    ("DECISION_MEM_LIMIT=lots", "DECISION_MEM_LIMIT must be a size"),
    ("DECISION_MEM_LIMIT=0m", "DECISION_MEM_LIMIT must be a size"),
])
def test_anomaly_mode_and_decision_memory_are_validated(compose_copy, tools, setting, message):
    result = switch(compose_copy, tools, "edge", "--vm", "edge", "--set", setting, "--dry-run")
    assert result.returncode == 2
    assert message in result.stderr
