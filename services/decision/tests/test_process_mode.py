import json
import os
import random
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from prometheus_client import generate_latest

from agri_common.config import ConfigError
from agri_common.testing import FakeBroker, FakeClock
from decision.config import load_config
from decision.service import DecisionService

WAIT_S = 90.0


def wait_for(condition, timeout=WAIT_S):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def busy_worker(inputs, outputs, parent_pid):
    time.sleep(600)


class ProcessHarness:
    def __init__(self, tmp_path, scorer_target=None, **env):
        self.clock = FakeClock()
        self.broker = FakeBroker()
        values = {
            "PLACEMENT": "fog",
            "MQTT_HOST": "broker",
            "SF_DB_PATH": str(tmp_path / "decision.db"),
            "SF_STATUS_INTERVAL_S": "3600",
            "ANOMALY_MODE": "process",
        }
        values.update(env)
        self.config = load_config(values)
        self.client = self.broker.client(self.config.mqtt.client_id)
        self.service = DecisionService(self.config, self.client, clock=self.clock, scorer_target=scorer_target)
        self.counter = 0
        self.stopped = False

    def stop(self):
        if not self.stopped:
            self.stopped = True
            self.service.stop()

    def reading(self, device="d1", rng=None):
        rng = rng or random.Random(self.counter)
        self.counter += 1
        message = {
            "device_id": device,
            "arch": "fog",
            "ts": self.clock(),
            "soil_moisture": 40 + rng.gauss(0, 0.3),
            "temp_c": 20 + rng.gauss(0, 0.2),
            "humidity": 60 + rng.gauss(0, 0.5),
            "source": "virtual",
            "msg_id": f"m{self.counter}",
        }
        self.broker.inject(f"agri/sensors/{device}", message)
        return message

    def anomalies(self):
        return self.broker.payloads("agri/anomaly/+")

    def metric(self, name, **labels):
        return self.service.metrics.value(name, **labels)


@pytest.fixture
def make_process(tmp_path):
    created = []

    def factory(scorer_target=None, **env):
        harness = ProcessHarness(tmp_path, scorer_target=scorer_target, **env)
        created.append(harness)
        return harness

    yield factory
    for harness in created:
        harness.stop()
        harness.service.publisher.close()


def test_mode_defaults_to_thread_without_a_mode_metric(harness):
    assert harness.config.anomaly_mode == "thread"
    assert harness.service.scorer is None
    assert "decision_anomaly_mode" not in generate_latest(harness.service.metrics.registry).decode()


def test_mode_is_validated():
    assert load_config({"PLACEMENT": "fog", "MQTT_HOST": "b", "ANOMALY_MODE": "process"}).anomaly_mode == "process"
    with pytest.raises(ConfigError):
        load_config({"PLACEMENT": "fog", "MQTT_HOST": "b", "ANOMALY_MODE": "fork"})


def test_process_mode_takes_no_detector(tmp_path):
    from decision.anomaly import AnomalyDetector

    config = load_config({"PLACEMENT": "fog", "MQTT_HOST": "broker", "SF_DB_PATH": str(tmp_path / "d.db"), "ANOMALY_MODE": "process"})
    with pytest.raises(ValueError):
        DecisionService(config, FakeBroker().client("decision-fog"), detector=AnomalyDetector())


def test_scores_in_the_child_process_are_published_like_the_thread_mode(make_process):
    harness = make_process()
    harness.service.start(run_loop=False)
    assert harness.metric("decision_anomaly_mode", mode="process") == 1
    for _ in range(70):
        harness.reading()
    assert wait_for(lambda: len(harness.anomalies()) == 10)
    anomalies = harness.anomalies()
    assert [item["msg_id"] for item in anomalies] == [f"m{number}" for number in range(61, 71)]
    assert all(set(item) == {"device_id", "arch", "ts", "score", "is_anomaly", "msg_id"} for item in anomalies)
    assert all(item["device_id"] == "d1" and item["arch"] == "fog" for item in anomalies)
    assert harness.metric("decision_messages_total", kind="anomaly", result="no_model") == 60
    assert harness.metric("decision_inference_seconds_count") == 10
    assert harness.metric("decision_training_seconds_count") == 1
    assert harness.metric("decision_anomaly_dropped_total") == 0
    assert harness.service.fatal is None


def test_full_queue_drops_the_reading_and_counts_it(make_process):
    harness = make_process(ANOMALY_QUEUE_SIZE="1")
    first = {"device_id": "d1", "arch": "fog", "ts": 1.0, "soil_moisture": 40.0, "msg_id": "a"}
    harness.service.accept_reading(first)
    harness.service.accept_reading({**first, "msg_id": "b"})
    harness.service.accept_reading({**first, "msg_id": "c"})
    assert harness.metric("decision_anomaly_dropped_total") == 2


def test_busy_child_fills_the_queue_and_readings_are_still_decided(make_process):
    harness = make_process(scorer_target=busy_worker, ANOMALY_QUEUE_SIZE="2")
    harness.service.start(run_loop=False)
    for soil in (20.0, 21.0, 22.0, 23.0, 24.0):
        harness.service.accept_reading({"device_id": "d1", "arch": "fog", "ts": harness.clock(), "soil_moisture": soil, "msg_id": f"s{soil}"})
    assert harness.metric("decision_anomaly_dropped_total") >= 3
    assert len(harness.broker.payloads("agri/cmd/d1")) == 1


def test_stop_ends_and_reaps_the_child(make_process):
    harness = make_process()
    harness.service.start(run_loop=False)
    process = harness.service.scorer.process
    assert wait_for(process.is_alive, 30)
    harness.stop()
    assert not process.is_alive()
    assert process.exitcode == 0
    assert harness.service.fatal is None


def test_stop_terminates_a_child_that_does_not_finish(make_process):
    harness = make_process(scorer_target=busy_worker)
    harness.service.start(run_loop=False)
    process = harness.service.scorer.process
    assert wait_for(process.is_alive, 30)
    started = time.monotonic()
    harness.stop()
    assert not process.is_alive() and process.exitcode is not None
    assert time.monotonic() - started < 15
    assert harness.service.fatal is None


def test_a_dead_child_is_fatal(make_process):
    harness = make_process()
    harness.service.start(run_loop=False)
    process = harness.service.scorer.process
    assert wait_for(process.is_alive, 30)
    process.kill()
    assert wait_for(lambda: harness.service.fatal is not None, 15)
    assert "exited" in harness.service.fatal


def test_main_process_does_not_import_sklearn_or_numpy(tmp_path):
    code = (
        "import sys\n"
        "import decision.__main__\n"
        "from agri_common.testing import FakeBroker\n"
        "from decision.config import load_config\n"
        "from decision.service import DecisionService\n"
        f"config = load_config({{'PLACEMENT': 'fog', 'MQTT_HOST': 'b', 'SF_DB_PATH': {str(tmp_path / 'd.db')!r}, 'ANOMALY_MODE': 'process'}})\n"
        "service = DecisionService(config, FakeBroker().client('decision-fog'))\n"
        "service.start(run_loop=False)\n"
        "service.accept_reading({'device_id': 'd1', 'arch': 'fog', 'ts': 1.0, 'soil_moisture': 40.0, 'msg_id': 'a'})\n"
        "service.stop()\n"
        "service.publisher.close()\n"
        "print(sorted(name for name in ('sklearn', 'numpy', 'scipy') if name in sys.modules))\n"
    )
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=environment)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "[]"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.skipif(sys.platform != "linux", reason="SIGTERM and /proc are Linux only")
def test_sigterm_stops_the_service_and_its_child(tmp_path):
    port = free_port()
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(path for path in sys.path if path),
        "PLACEMENT": "fog",
        "MQTT_HOST": "127.0.0.1",
        "MQTT_PORT": str(free_port()),
        "SF_DB_PATH": str(tmp_path / "d.db"),
        "METRICS_PORT": str(port),
        "ANOMALY_MODE": "process",
    }
    service = subprocess.Popen([sys.executable, "-m", "decision"], env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    children_file = Path(f"/proc/{service.pid}/task/{service.pid}/children")
    try:
        assert wait_for(lambda: children_file.exists() and children_file.read_text().split() != [], 60)
        children = [int(pid) for pid in children_file.read_text().split()]
        service.send_signal(signal.SIGTERM)
        assert service.wait(30) == 0
        for pid in children:
            assert wait_for(lambda pid=pid: not Path(f"/proc/{pid}").exists(), 10)
    finally:
        if service.poll() is None:
            service.kill()
            service.wait(10)


def test_anomaly_payload_in_process_mode_is_the_schema_payload(make_process):
    harness = make_process()
    harness.service.start(run_loop=False)
    for _ in range(61):
        harness.reading()
    assert wait_for(lambda: len(harness.anomalies()) == 1)
    message = harness.broker.messages("agri/anomaly/+")[0]
    assert message.topic == "agri/anomaly/d1"
    assert json.loads(message.payload)["msg_id"] == "m61"
