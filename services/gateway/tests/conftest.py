import pytest

from agri_common.testing import FakeBroker, FakeClock
from gateway.config import load_config
from gateway.service import Gateway

FOG = "fog"
CLOUD = "cloud"


def sensor(device="vs-edge1-0001", msg_id="m1", clock=None, **changes):
    message = {
        "device_id": device,
        "arch": "fog",
        "ts": clock() if clock else 1_760_000_000.0,
        "soil_moisture": 40.0,
        "temp_c": 20.0,
        "humidity": 60.0,
        "source": "virtual",
        "msg_id": msg_id,
    }
    message.update(changes)
    return message


class Harness:
    def __init__(self, tmp_path, **env):
        self.clock = FakeClock()
        self.fog = FakeBroker(FOG)
        self.cloud = FakeBroker(CLOUD)
        values = {
            "PLACEMENT": "fog",
            "MQTT_HOST": FOG,
            "SF_DB_PATH": str(tmp_path / "gateway.db"),
            "SF_STATUS_INTERVAL_S": "3600",
        }
        values.update(env)
        self.config = load_config(values)
        brokers = {FOG: self.fog, CLOUD: self.cloud}
        self.device = brokers[self.config.mqtt.host].client(self.config.mqtt.client_id)
        self.target = self.device
        if self.config.upstream is not None:
            self.target = brokers[self.config.upstream.host].client(self.config.upstream.client_id)
        self.sync_upstream = None
        if self.config.sync_upstream is not None:
            self.sync_upstream = brokers[self.config.sync_upstream.host].client(self.config.sync_upstream.client_id)
        self.gateway = Gateway(self.config, self.device, self.target, clock=self.clock, sync_upstream=self.sync_upstream)
        self.gateway.start(run_loop=False)

    def send(self, topic, message):
        self.fog.inject(topic, message, sender="device")

    def metric(self, name, **labels):
        return self.gateway.metrics.value(name, **labels)


@pytest.fixture
def make_harness(tmp_path):
    created = []

    def factory(**env):
        harness = Harness(tmp_path, **env)
        created.append(harness)
        return harness

    yield factory
    for harness in created:
        harness.gateway.publisher.close()
        if harness.gateway.sync is not None:
            harness.gateway.sync.publisher.close()


CLOUD_ENV = {"PLACEMENT": "cloud", "UPSTREAM_MQTT_HOST": CLOUD}
