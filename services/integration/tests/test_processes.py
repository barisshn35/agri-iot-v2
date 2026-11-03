import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from conftest import PLACEMENTS
from minibroker import MiniBroker

from agri_common import schema
from agri_common.config import MqttSettings
from agri_common.mqtt import MqttClient

SERVICES = Path(__file__).resolve().parents[2]
PYTHONPATH = os.pathsep.join(str(SERVICES / name) for name in ("common", "sfqueue", "decision", "gateway", "vsensors"))
WAIT_S = 45.0


def wait_for(condition, timeout=WAIT_S):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def scrape(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3) as response:
        return response.read().decode()


def spawn(module, env, log_path):
    full_env = {**os.environ, "PYTHONPATH": PYTHONPATH, **env}
    log = open(log_path, "w", encoding="utf-8")
    process = subprocess.Popen([sys.executable, "-m", module], env=full_env, stdout=log, stderr=subprocess.STDOUT)
    process.log_file = log
    return process


def stop(process):
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(10)
    process.log_file.close()


@pytest.fixture
def brokers():
    fog, cloud = MiniBroker().start(), MiniBroker().start()
    yield fog, cloud
    fog.stop()
    cloud.stop()


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_real_processes_over_real_sockets(brokers, tmp_path, placement):
    fog, cloud = brokers
    decision_broker = cloud if placement == "cloud" else fog
    replay = tmp_path / "replay.csv"
    replay.write_text("ts,soil_moisture,temp_c,humidity\n1760000000,20,20,60\n1760000060,20,20,60\n", encoding="utf-8")
    ports = {"gateway": free_port(), "decision": free_port(), "vsensors": free_port()}
    common = {"PLACEMENT": placement, "EDGE_ID": "edge1", "LOG_LEVEL": "warning"}
    gateway_env = {
        **common,
        "MQTT_HOST": "127.0.0.1",
        "MQTT_PORT": str(fog.port),
        "UPSTREAM_MQTT_HOST": "127.0.0.1",
        "UPSTREAM_MQTT_PORT": str(cloud.port),
        "UPSTREAM_MQTT_TLS": "off",
        "SF_DB_PATH": str(tmp_path / "gateway.db"),
        "METRICS_PORT": str(ports["gateway"]),
    }
    decision_env = {
        **common,
        "MQTT_HOST": "127.0.0.1",
        "MQTT_PORT": str(decision_broker.port),
        "NET_PROFILE": "good",
        "SF_DB_PATH": str(tmp_path / "decision.db"),
        "METRICS_PORT": str(ports["decision"]),
    }
    fleet_env = {
        **common,
        "MQTT_HOST": "127.0.0.1",
        "MQTT_PORT": str(fog.port),
        "DEVICES": "2",
        "SENSOR_INTERVAL_S": "1",
        "VSENSORS_MODE": "replay",
        "REPLAY_PATH": str(replay),
        "RUN_ID": "smoke",
        "LABELS_PATH": str(tmp_path / "labels.csv"),
        "METRICS_PORT": str(ports["vsensors"]),
    }
    processes = [
        spawn("decision", decision_env, tmp_path / "decision.log"),
        spawn("gateway", gateway_env, tmp_path / "gateway.log"),
    ]
    time.sleep(3.0)
    processes.append(spawn("vsensors", fleet_env, tmp_path / "vsensors.log"))
    try:
        reached = wait_for(lambda: len(decision_broker.payloads(f"agri/results/{placement}")) >= 2)
        logs = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("*.log"))
        assert reached, logs
        for process in processes:
            assert process.poll() is None, logs
        gateway_metrics = scrape(ports["gateway"])
        decision_metrics = scrape(ports["decision"])
        fleet_metrics = scrape(ports["vsensors"])
        assert f'gw_info{{placement="{placement}",publisher="sf_queue"}} 1.0' in gateway_metrics
        assert "sf_store_enabled 1.0" in gateway_metrics
        assert f'decision_info{{placement="{placement}",store_and_forward="on"}} 1.0' in decision_metrics
        assert "sf_queue_length 0.0" in decision_metrics
        assert "vs_devices 2.0" in fleet_metrics
    finally:
        for process in processes:
            stop(process)
    for result in decision_broker.payloads(f"agri/results/{placement}"):
        schema.validate("results", result)
        assert result["profile"] == "good"
    raw_commands = fog.payloads("raw/agri/edge1/cmd/+")
    assert {c["msg_id"] for c in raw_commands} >= {r["msg_id"] for r in decision_broker.payloads(f"agri/results/{placement}")}
    assert (tmp_path / "labels.csv").read_text(encoding="utf-8").startswith("run_id,device_id,ts,seq,kind,field,episode")


def test_mqtt_client_over_a_real_socket(brokers):
    fog, _ = brokers
    client = MqttClient(MqttSettings(host="127.0.0.1", port=fog.port, client_id="socket-test"))
    received, acked, states = [], [], []
    client.add_connection_listener(states.append)
    client.subscribe("a/+", 1, lambda topic, payload: received.append((topic, payload)))
    assert client.publish("a/1", b"early") is False
    client.start()
    try:
        assert wait_for(client.is_connected, 10)
        time.sleep(0.3)
        assert client.publish("a/1", b"x", 1, on_ack=lambda: acked.append(True))
        assert wait_for(lambda: acked and received, 10)
        assert received == [("a/1", b"x")]
    finally:
        client.stop()
    assert states[0] is True
