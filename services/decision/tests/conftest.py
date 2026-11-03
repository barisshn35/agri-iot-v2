import json

import pytest

from agri_common.testing import FakeBroker, FakeClock
from decision.config import load_config
from decision.service import DecisionService

HOST = "broker"


class Harness:
    def __init__(self, tmp_path, **env):
        self.clock = FakeClock()
        self.broker = FakeBroker()
        values = {
            "PLACEMENT": "fog",
            "MQTT_HOST": HOST,
            "SF_DB_PATH": str(tmp_path / "decision.db"),
            "SF_STATUS_INTERVAL_S": "3600",
        }
        values.update(env)
        self.config = load_config(values)
        self.client = self.broker.client(self.config.mqtt.client_id)
        self.detector = None
        self.service = DecisionService(self.config, self.client, detector=self.detector, clock=self.clock, anomaly_inline=True)
        self.service.start(run_loop=False)
        self.counter = 0

    def reading(self, soil, device="d1", msg_id=None, arch=None, ts=None, **extra):
        self.counter += 1
        message = {
            "device_id": device,
            "arch": arch or self.config.placement,
            "ts": ts if ts is not None else self.clock(),
            "soil_moisture": soil,
            "temp_c": 20.0,
            "humidity": 60.0,
            "source": "virtual",
            "msg_id": msg_id or f"m{self.counter}",
        }
        message.update(extra)
        self.broker.inject(f"agri/sensors/{device}", message)
        return message

    def confirm(self, command, device="d1", ts=None):
        message = {
            "device_id": device,
            "arch": self.config.placement,
            "ts": ts if ts is not None else self.clock(),
            "action": command["action"],
            "reason": "threshold",
            "decision_ms": 1.0,
            "msg_id": command["msg_id"],
        }
        self.broker.inject(f"agri/actuator/{device}", message)
        return message

    def commands(self, device="+"):
        return self.broker.payloads(f"agri/cmd/{device}")

    def results(self):
        return self.broker.payloads(f"agri/results/{self.config.placement}")

    def metric(self, name, **labels):
        return self.service.metrics.value(name, **labels)


@pytest.fixture
def make_harness(tmp_path):
    created = []

    def factory(**env):
        harness = Harness(tmp_path, **env)
        created.append(harness)
        return harness

    yield factory
    for harness in created:
        harness.service.publisher.close()


@pytest.fixture
def harness(make_harness):
    return make_harness()


def loads(message):
    return json.loads(message.payload)
