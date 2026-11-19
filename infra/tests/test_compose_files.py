import re
import shutil
import subprocess
import time
import uuid

import pytest
import yaml

from conftest import COMPOSE, INFRA, REPO, interpolate, read_env_file

VMS = ("edge", "fog", "cloud", "hub")
TOOLS = {"cadvisor", "mosquitto-exporter"}
BASE_IMAGES = {"agri-iot/gateway:0.1.0", "agri-iot/decision:0.1.0", "agri-iot/vsensors:0.1.0", "agri-iot/nodewatch:0.1.0"}
ARCHITECTURE = (REPO / "docs" / "architecture.md").read_text(encoding="utf-8")
EDGE_ENV_FIXTURE = INFRA / "tests" / "fixtures" / "edge1.env"
IDENTITY_KEYS = {"EDGE_ID", "NODE_ID", "MQTT_HOST", "MQTT_PORT", "FIELD_IP", "MGMT_IP"}


def env_files(vm):
    files = [EDGE_ENV_FIXTURE] if vm == "edge" else []
    return [*files, COMPOSE / vm / ".env.example"]


def example_env(vm):
    env = {}
    for path in env_files(vm):
        env.update(read_env_file(path))
    return env


def stack(vm, overrides=None):
    env = {**example_env(vm), **(overrides or {})}
    text = (COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8")
    return yaml.safe_load(interpolate(text, env))


def services(vm):
    return stack(vm)["services"]


def all_services():
    return [(vm, name) for vm in VMS for name in services(vm)]


ALL = all_services()


def test_project_names():
    assert {vm: stack(vm)["name"] for vm in VMS} == {vm: f"agri-{vm}" for vm in VMS}


@pytest.mark.parametrize("vm", VMS)
def test_required_variables_have_values_in_the_example(vm):
    text = (COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8")
    env = example_env(vm)
    for name in re.findall(r"\$\{([A-Z_0-9]+):\?", text):
        assert env.get(name), f"{vm}: {name} must be non-empty"
    interpolate(text, env)


def test_edge_identity_comes_only_from_edge_env():
    example = read_env_file(COMPOSE / "edge" / ".env.example")
    assert not IDENTITY_KEYS & set(example)
    assert set(read_env_file(EDGE_ENV_FIXTURE)) == IDENTITY_KEYS


def test_edge_env_fixture_is_what_edge_new_writes():
    from agri_infra import edge

    _, _, files = edge.plan(1, str(INFRA / "inventory.yml"))
    assert EDGE_ENV_FIXTURE.read_text(encoding="utf-8") == files["edge.env"]


def test_edge2_keeps_its_identity_with_the_example_env():
    from agri_infra import edge

    _, _, files = edge.plan(2, str(INFRA / "inventory.yml"))
    edge2 = dict(line.split("=", 1) for line in files["edge.env"].splitlines())
    env = {**edge2, **read_env_file(COMPOSE / "edge" / ".env.example")}
    text = (COMPOSE / "edge" / "docker-compose.yml").read_text(encoding="utf-8")
    data = yaml.safe_load(interpolate(text, env))["services"]
    assert data["vsensors"]["environment"]["EDGE_ID"] == "edge2"
    assert data["gateway"]["environment"]["NODE_ID"] == "edge2"
    assert data["vsensors"]["ports"] == ["10.20.0.22:9109:9109"]


@pytest.mark.parametrize("vm", VMS)
def test_secrets_in_the_example_are_empty(vm):
    for key, value in read_env_file(COMPOSE / vm / ".env.example").items():
        if "PASSWORD" in key or "SECRET" in key or "KEY" in key:
            assert value == "", key


@pytest.mark.parametrize("vm", VMS)
def test_no_env_file_directive_that_would_break_config(vm):
    for name, service in services(vm).items():
        assert "env_file" not in service, name


@pytest.mark.parametrize("vm", VMS)
def test_uses_only_defined_variable_names(vm):
    defined = set(re.findall(r"`([A-Z][A-Z0-9_]+)`", ARCHITECTURE))
    local = {"AGRI_VERSION", "LOG_MAX_SIZE", "LOG_MAX_FILE", "FIELD_IP", "WAN_B_IP", "VSENSORS_DATA_DIR"}
    pattern = re.compile(r"^(VSENSORS|GATEWAY|DECISION|EXPORTER|NODEWATCH)_(MQTT_USER|MQTT_PASSWORD|MEM_LIMIT)$")
    text = (COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8")
    for name in re.findall(r"\$\{([A-Z_0-9]+)", text):
        assert name in defined or name in local or pattern.match(name), name


@pytest.mark.parametrize("vm,name", ALL)
def test_restart_policy(vm, name):
    assert services(vm)[name]["restart"] in ("unless-stopped", "on-failure:3")


def test_fleet_does_not_restart_after_a_clean_end():
    assert services("edge")["vsensors"]["restart"] == "on-failure:3"


@pytest.mark.parametrize("vm,name", ALL)
def test_healthcheck(vm, name):
    check = services(vm)[name]["healthcheck"]
    if name == "mosquitto-exporter":
        assert check == {"disable": True}
    else:
        assert check["test"][0] == "CMD"
        assert "interval" in check and "retries" in check


PROC_NET_TCP = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    "   0: 00000000:22B3 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1883        0 1234 1\n"
)
PROC_NET_TCP6 = (
    "  sl  local_address                         remote_address                        st tx_queue rx_queue\n"
    "   0: 00000000000000000000000000000000:22B3 00000000000000000000000000000000:0000 0A 00000000:00000000\n"
)
NOT_LISTENING = (
    "   1: 0100007F:22B3 0100007F:D431 01 00000000:00000000 00:00000000 00000000  1883\n"
    "   2: 00000000:075B 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1883\n"
)


def listener_pattern(check):
    assert check["test"][:3] == ["CMD", "sh", "-c"]
    command = check["test"][3]
    assert command.startswith("cat /proc/net/tcp /proc/net/tcp6 2>/dev/null | grep -qE ")
    return re.compile(command.split("grep -qE ", 1)[1].strip("'"))


def test_cloud_broker_healthcheck_opens_no_connection_to_the_tls_listener():
    check = services("cloud")["mosquitto"]["healthcheck"]
    text = " ".join(check["test"])
    assert "nc" not in check["test"] and "127.0.0.1" not in text and "mosquitto_sub" not in text
    assert "PASSWORD" not in text.upper()
    pattern = listener_pattern(check)
    assert pattern.search(PROC_NET_TCP)
    assert pattern.search(PROC_NET_TCP6)
    assert not pattern.search(NOT_LISTENING)
    assert f"{8883:04X}" == "22B3"


def test_no_healthcheck_connects_to_a_tls_listener():
    for vm in ("cloud", "hub"):
        check = services(vm)["mosquitto"]["healthcheck"]["test"]
        assert not ("nc" in check and "8883" in check), vm


def test_cloud_broker_publishes_only_its_tls_port():
    assert services("cloud")["mosquitto"]["ports"] == ["10.10.3.1:8883:8883", "10.20.0.11:8883:8883"]
    assert "expose" not in services("cloud")["mosquitto"]
    listeners = re.findall(r"^listener\s+(\S+)", (REPO / "broker" / "cloud" / "mosquitto.conf").read_text(encoding="utf-8"), re.M)
    assert listeners == ["8883"]


def docker_works():
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True, timeout=60).returncode == 0


def docker(*args, timeout=120):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def start_broker(name, image, port):
    config = f'printf "listener {port}\\nallow_anonymous true\\nconnection_messages true\\nlog_type all\\n" > /tmp/m.conf && exec mosquitto -c /tmp/m.conf'
    result = docker("run", "-d", "--name", name, image, "sh", "-c", config, timeout=300)
    assert result.returncode == 0, result.stderr
    pattern = f":{port:04X} [0-9A-F]+:0000 0A "
    for _ in range(40):
        probe = docker("exec", name, "sh", "-c", f"cat /proc/net/tcp /proc/net/tcp6 2>/dev/null | grep -qE '{pattern}'")
        if probe.returncode == 0:
            return
        time.sleep(0.5)
    raise AssertionError(f"{image} did not listen on {port}: {docker('logs', name).stdout}")


@pytest.mark.skipif(not docker_works(), reason="docker not available, CI runs this")
def test_cloud_broker_healthcheck_in_the_real_image():
    check = services("cloud")["mosquitto"]["healthcheck"]["test"]
    image = services("cloud")["mosquitto"]["image"]
    listening, other = f"agri-hc-{uuid.uuid4().hex[:8]}", f"agri-hc-{uuid.uuid4().hex[:8]}"
    try:
        start_broker(listening, image, 8883)
        start_broker(other, image, 1883)
        tools = docker("exec", listening, "sh", "-c", 'for t in sh cat grep; do readlink -f "$(command -v $t)"; done')
        assert tools.stdout.split() == ["/bin/busybox"] * 3, tools.stdout
        for _ in range(3):
            assert docker("exec", listening, *check[1:]).returncode == 0
        assert docker("exec", other, *check[1:]).returncode == 1
        logs = docker("logs", listening)
        text = logs.stdout + logs.stderr
        assert "New connection" not in text and "Client connection" not in text and "SSL" not in text, text
    finally:
        docker("rm", "-f", listening, other)


@pytest.mark.parametrize("vm,name", ALL)
def test_log_rotation(vm, name):
    logging = services(vm)[name]["logging"]
    assert logging["driver"] == "json-file"
    assert logging["options"]["max-size"] == "10m"
    assert str(logging["options"]["max-file"]) == "3"


@pytest.mark.parametrize("vm,name", ALL)
def test_non_root_except_cadvisor(vm, name):
    service = services(vm)[name]
    if name == "cadvisor":
        assert "user" not in service
    else:
        assert service["user"] not in ("0", "root", "0:0")
        assert service["cap_drop"] == ["ALL"]
    assert service["read_only"] is True
    assert "no-new-privileges:true" in service["security_opt"]


@pytest.mark.parametrize("vm", VMS)
def test_defined_bridge_network_and_no_host_network(vm):
    data = stack(vm)
    assert data["networks"]["agri"]["driver"] == "bridge"
    for name, service in data["services"].items():
        assert service["networks"] == ["agri"], name
        assert "network_mode" not in service, name


def test_subnets_differ():
    subnets = [stack(vm)["networks"]["agri"]["ipam"]["config"][0]["subnet"] for vm in VMS]
    assert len(set(subnets)) == len(VMS)
    assert not any(subnet.startswith(("10.10.", "10.20.", "10.30.", "192.168.50.", "172.28.")) for subnet in subnets)


def test_fog_broker_binds_the_three_required_addresses():
    assert services("fog")["mosquitto"]["ports"] == ["10.10.1.1:1883:1883", "127.0.0.1:1883:1883", "10.20.0.12:1884:1884"]


def test_cloud_broker_is_tls_on_wan_b_and_mgmt():
    assert services("cloud")["mosquitto"]["ports"] == ["10.10.3.1:8883:8883", "10.20.0.11:8883:8883"]


def test_hub_broker_binds_field_address():
    assert services("hub")["mosquitto"]["ports"] == ["192.168.50.1:1883:1883", "192.168.50.1:8883:8883", "127.0.0.1:1883:1883", "10.30.0.2:1883:1884"]


def test_field_ip_default_matches_the_inventory():
    assert "${FIELD_IP:-10.10.1.1}" in (COMPOSE / "fog" / "docker-compose.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("vm", ("fog", "cloud", "hub"))
def test_containers_reach_the_local_broker_by_service_name(vm):
    for name, service in services(vm).items():
        if name in ("gateway", "decision", "nodewatch"):
            assert service["environment"]["MQTT_HOST"] == "mosquitto", name
            assert service["depends_on"]["mosquitto"]["condition"] == "service_healthy"


def test_edge_containers_reach_fog_over_field_net():
    for name in ("vsensors", "gateway", "decision"):
        assert services("edge")[name]["environment"]["MQTT_HOST"] == "10.10.1.1"
        assert "depends_on" not in services("edge")[name]
    assert "mosquitto" not in services("edge")


def test_no_container_uses_loopback_for_the_broker():
    for vm, name in ALL:
        environment = services(vm)[name].get("environment") or {}
        assert environment.get("MQTT_HOST") not in ("127.0.0.1", "localhost"), (vm, name)
        assert "127.0.0.1" not in str(environment.get("BROKER_ENDPOINT", "")), (vm, name)


def test_cloud_clients_use_tls_by_the_name_in_the_certificate():
    decision = services("cloud")["decision"]["environment"]
    assert decision["MQTT_PORT"] == "8883"
    assert decision["MQTT_TLS"] == "on"
    assert decision["MQTT_CA_FILE"] == "/certs/ca.crt"
    exporter = services("cloud")["mosquitto-exporter"]["environment"]
    assert exporter["BROKER_ENDPOINT"] == "ssl://mosquitto:8883"
    assert exporter["SSL_CERT_FILE"] == "/certs/ca.crt"
    script = (REPO / "broker" / "gen-server-cert.sh").read_text(encoding="utf-8")
    assert "cloud) names=(10.10.3.1 10.20.0.11 mosquitto" in script


def test_gateway_upstream_settings():
    for vm, user in (("fog", "gateway-fog"), ("hub", "hub")):
        environment = services(vm)["gateway"]["environment"]
        assert environment["UPSTREAM_MQTT_TLS"] == "on"
        assert environment["UPSTREAM_MQTT_CA_FILE"] == "/certs/ca.crt"
        assert environment["UPSTREAM_MQTT_USER"] == user
    assert services("fog")["gateway"]["environment"]["UPSTREAM_MQTT_HOST"] == "10.10.3.1"
    assert services("hub")["gateway"]["environment"]["RAW_PREFIX"] == "raw/agri"
    assert "RAW_PREFIX" not in services("fog")["gateway"]["environment"]


def test_ca_mounts_fail_fast_when_missing():
    for vm, name in (("fog", "gateway"), ("hub", "gateway"), ("cloud", "decision"), ("cloud", "mosquitto-exporter")):
        mounts = [volume for volume in services(vm)[name]["volumes"] if isinstance(volume, dict)]
        assert mounts[0]["target"] == "/certs/ca.crt"
        assert mounts[0]["read_only"] is True
        assert mounts[0]["bind"]["create_host_path"] is False


def test_node_ids_are_stable_and_unique_per_vm():
    assert services("edge")["gateway"]["environment"]["NODE_ID"] == "edge1"
    assert services("edge")["decision"]["environment"]["NODE_ID"] == "edge1"
    other = stack("edge", {"EDGE_ID": "edge7", "NODE_ID": "edge7"})["services"]
    assert other["gateway"]["environment"]["NODE_ID"] == "edge7"
    assert other["gateway"]["environment"]["MQTT_USER"] == "gateway-edge7"
    assert other["decision"]["environment"]["MQTT_USER"] == "decision-edge7"
    assert other["vsensors"]["environment"]["MQTT_USER"] == "edge7"
    for vm, expected in (("fog", "fog"), ("cloud", "cloud"), ("hub", "hub")):
        for name in ("gateway", "decision"):
            if name in services(vm):
                assert services(vm)[name]["environment"]["NODE_ID"] == expected


@pytest.mark.parametrize("placement", ["edge", "fog", "cloud"])
def test_node_id_does_not_depend_on_the_placement(placement):
    data = stack("fog", {"PLACEMENT": placement})["services"]
    assert data["gateway"]["environment"]["NODE_ID"] == "fog"
    assert data["gateway"]["environment"]["PLACEMENT"] == placement


def test_edge_decision_limit():
    decision = services("edge")["decision"]
    assert decision["cpus"] == 0.25
    assert decision["mem_limit"] == "256m"


def test_edge_decision_memory_can_be_raised_per_run():
    assert stack("edge", {"DECISION_MEM_LIMIT": "320m"})["services"]["decision"]["mem_limit"] == "320m"


@pytest.mark.parametrize("vm", ["edge", "fog", "cloud"])
def test_decision_anomaly_mode_defaults_to_thread(vm):
    assert services(vm)["decision"]["environment"]["ANOMALY_MODE"] == "thread"
    assert stack(vm, {"ANOMALY_MODE": "process"})["services"]["decision"]["environment"]["ANOMALY_MODE"] == "process"


@pytest.mark.parametrize("vm,cpus,memory", [("edge", 0.1, "96m"), ("fog", 0.2, "128m"), ("cloud", 0.2, "128m"), ("hub", 0.2, "128m")])
def test_cadvisor(vm, cpus, memory):
    cadvisor = services(vm)["cadvisor"]
    assert cadvisor["profiles"] == ["metrics"]
    assert cadvisor["cpus"] == cpus
    assert cadvisor["mem_limit"] == memory
    assert "--housekeeping_interval=10s" in cadvisor["command"]
    assert "--enable_metrics=cpu,memory" in cadvisor["command"]
    raw = (COMPOSE / vm / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"${MGMT_IP:-127.0.0.1}:9111:8080"' in raw


@pytest.mark.parametrize("vm", ("fog", "cloud", "hub"))
def test_mosquitto_exporter(vm):
    exporter = services(vm)["mosquitto-exporter"]
    assert exporter["profiles"] == ["metrics"]
    assert exporter["environment"]["BIND_ADDRESS"] == "0.0.0.0:9234"
    assert "9234:9234" in exporter["ports"][0]
    assert "| Metrics ports |" in ARCHITECTURE and "mosquitto-exporter 9234" in ARCHITECTURE


def test_no_exporter_on_edge():
    assert "mosquitto-exporter" not in services("edge")


@pytest.mark.parametrize("vm,name,port", [
    ("edge", "vsensors", 9109), ("edge", "gateway", 9110), ("edge", "decision", 9108),
    ("fog", "gateway", 9110), ("fog", "decision", 9108), ("cloud", "decision", 9108),
    ("hub", "gateway", 9110), ("hub", "decision", 9108), ("hub", "nodewatch", 9112),
])
def test_metrics_are_published_on_the_management_address_only(vm, name, port):
    service = services(vm)[name]
    address = example_env(vm)["MGMT_IP"]
    assert service["ports"] == [f"{address}:{port}:{port}"]
    assert service["environment"]["METRICS_PORT"] == str(port)


def test_mgmt_addresses_match_the_inventory():
    raw = yaml.safe_load((INFRA / "inventory.yml").read_text(encoding="utf-8"))
    addresses = {vm["name"]: vm["mgmt_ip"] for vm in raw["vms"]}
    for vm in ("fog", "cloud"):
        assert read_env_file(COMPOSE / vm / ".env.example")["MGMT_IP"] == addresses[vm]


def test_vsensors_flushes_labels_on_stop():
    vsensors = services("edge")["vsensors"]
    assert int(vsensors["stop_grace_period"].rstrip("s")) >= 20
    assert vsensors["volumes"] == ["/var/lib/agri-iot/vsensors:/data"]
    assert vsensors["environment"]["LABELS_PATH"] == "/data/labels.csv"


def test_queues_are_sized_for_the_outage():
    for vm, name in ALL:
        if name in ("gateway", "decision"):
            assert str(services(vm)[name]["environment"]["SF_MAX_MESSAGES"]) == "660000", (vm, name)


def test_broker_state_lives_in_a_named_volume():
    for vm in ("fog", "cloud", "hub"):
        assert "mosquitto-data:/mosquitto/data" in services(vm)["mosquitto"]["volumes"]
        assert f"../../../broker/{vm}:/mosquitto/config:ro" in services(vm)["mosquitto"]["volumes"]


def test_hub_uses_the_same_images_as_fog():
    fog, hub = services("fog"), services("hub")
    for name in fog:
        assert hub[name]["image"] == fog[name]["image"], name


def test_images_follow_the_name_rule():
    for vm, name in ALL:
        image = services(vm)[name]["image"]
        if name not in ("mosquitto", *TOOLS):
            assert image == f"agri-iot/{name}:0.1.0"


def test_buildable_images_point_at_existing_dockerfiles():
    for vm, name in ALL:
        build = services(vm)[name].get("build")
        if build:
            assert (COMPOSE / vm / build["context"] / build["dockerfile"]).resolve().is_file(), name


def test_optional_services_have_a_profile_named_after_them():
    for vm, name in ALL:
        service = services(vm)[name]
        if name == "mosquitto":
            assert "profiles" not in service
        elif name in TOOLS:
            assert service["profiles"] == ["metrics"]
        else:
            assert service["profiles"] == [name]


def test_service_and_port_names_are_the_defined_ones():
    row = next(line for line in ARCHITECTURE.splitlines() if line.startswith("| Compose services |"))
    defined = set(re.findall(r"`([a-z-]+)`", row))
    assert {name for _, name in ALL} == defined


@pytest.mark.skipif(not shutil.which("docker"), reason="docker not available, CI runs this")
@pytest.mark.parametrize("vm", VMS)
def test_docker_compose_config(vm):
    directory = COMPOSE / vm
    env_arguments = [argument for path in env_files(vm) for argument in ("--env-file", str(path))]
    result = subprocess.run(
        ["docker", "compose", *env_arguments, "-f", str(directory / "docker-compose.yml"), "--profile", "metrics", "config", "--quiet"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_upstream_sync_is_off_by_default_and_only_on_the_sync_path():
    fog = services("fog")
    assert fog["gateway"]["environment"]["UPSTREAM_SYNC"] == "off"
    assert fog["gateway"]["environment"]["SYNC_FORWARD"] == "on"
    for vm in ("fog", "edge"):
        decision = services(vm)["decision"]["environment"]
        assert decision["UPSTREAM_SYNC"] == "off" and decision["SYNC_SUMMARY_S"] == "60"
    assert "SYNC_FORWARD" not in services("edge")["gateway"]["environment"]
    assert "UPSTREAM_SYNC" not in services("cloud")["decision"]["environment"]
    on = stack("fog", {"UPSTREAM_SYNC": "on", "SYNC_SUMMARY_S": "30"})["services"]
    assert on["gateway"]["environment"]["UPSTREAM_SYNC"] == "on"
    assert on["decision"]["environment"]["SYNC_SUMMARY_S"] == "30"
