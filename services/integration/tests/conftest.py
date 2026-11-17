from __future__ import annotations

from collections import Counter

import pytest

from agri_common import schema
from agri_common.testing import FakeBroker, FakeClock
from decision.anomaly import AnomalyDetector
from decision.config import load_config as load_decision
from decision.service import DecisionService
from gateway.config import load_config as load_gateway
from gateway.service import Gateway
from vsensors.config import load_settings
from vsensors.datasets import load_esp32
from vsensors.fleet import Fleet

FOG_HOST = "fog-broker"
CLOUD_HOST = "cloud-broker"
PLACEMENTS = ["edge", "fog", "cloud"]
STEP_S = 0.25
SOIL_CYCLE_S = 130
SOIL_LOW = 20.0
SOIL_HIGH = 55.0


class RecordingDecision(DecisionService):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.accepted: list[str] = []

    def accept_reading(self, reading):
        self.accepted.append(reading["msg_id"])
        super().accept_reading(reading)


class Testbed:
    __test__ = False

    def __init__(self, placement, tmp_path, edges=("edge1", "edge2"), devices=3, store_and_forward=True, anomaly=False, sync=False, **extra):
        self.placement = placement
        self.sync = sync
        self.tmp_path = tmp_path
        self.edges = edges
        self.devices = devices
        self.store_and_forward = store_and_forward
        self.anomaly = anomaly
        self.extra = extra
        self.clock = FakeClock()
        self.fog = FakeBroker("fog")
        self.cloud = FakeBroker("cloud")
        self.brokers = {FOG_HOST: self.fog, CLOUD_HOST: self.cloud}
        self.decision_broker = self.cloud if placement == "cloud" else self.fog
        self.gateways: list[Gateway] = []
        self.decisions: list[RecordingDecision] = []
        self.fleets: list[Fleet] = []
        if placement == "edge":
            for edge in edges:
                self.add_gateway(edge)
                self.add_decision(edge)
            if sync:
                self.add_gateway(None)
        else:
            self.add_gateway(None)
            self.add_decision(None)
        for edge in edges:
            self.add_fleet(edge)

    def _client(self, settings):
        return self.brokers[settings.host].client(settings.client_id, settings.clean_session)

    def gateway_env(self, edge):
        name = edge or "fog"
        env = {
            "PLACEMENT": self.placement,
            "MQTT_HOST": FOG_HOST,
            "NODE_ID": name,
            "GATEWAY_PUBLISHER": "auto" if self.store_and_forward else "direct",
            "SF_DB_PATH": str(self.tmp_path / f"gateway-{name}.db"),
            "SF_STATUS_INTERVAL_S": "5",
        }
        if edge:
            env["EDGE_ID"] = edge
        if self.placement == "cloud":
            env["UPSTREAM_MQTT_HOST"] = CLOUD_HOST
        if self.sync:
            env["UPSTREAM_SYNC"] = "on"
            env["SYNC_SF_DB_PATH"] = str(self.tmp_path / f"sync-{name}.db")
            if not edge:
                env.update(SYNC_FORWARD="on", UPSTREAM_MQTT_HOST=CLOUD_HOST)
        env.update(self.extra.get("gateway", {}))
        return env

    def add_gateway(self, edge):
        config = load_gateway(self.gateway_env(edge))
        device = self._client(config.mqtt)
        target = self._client(config.upstream) if config.upstream else device
        sync_upstream = self._client(config.sync_upstream) if config.sync_upstream else None
        gateway = Gateway(config, device, target, clock=self.clock, sync_upstream=sync_upstream)
        gateway.start(run_loop=False)
        self.gateways.append(gateway)
        return gateway

    def add_decision(self, edge):
        name = edge or self.placement
        host = CLOUD_HOST if self.placement == "cloud" else FOG_HOST
        env = {
            "PLACEMENT": self.placement,
            "MQTT_HOST": host,
            "NODE_ID": name,
            "DECISION_STORE_AND_FORWARD": "on" if self.store_and_forward else "off",
            "SF_DB_PATH": str(self.tmp_path / f"decision-{name}.db"),
            "SF_STATUS_INTERVAL_S": "5",
            "ACK_TIMEOUT_S": "3600",
            "NET_PROFILE": "rural",
            "EXPERIMENT_DEVICES": str(self.devices * len(self.edges)),
        }
        if edge:
            env["EDGE_ID"] = edge
        if self.sync:
            env.update(UPSTREAM_SYNC="on", SYNC_SUMMARY_S="10")
        env.update(self.extra.get("decision", {}))
        config = load_decision(env)
        detector = AnomalyDetector() if self.anomaly else None
        decision = RecordingDecision(config, self._client(config.mqtt), detector=detector, clock=self.clock, anomaly_inline=True)
        decision.start(run_loop=False)
        self.decisions.append(decision)
        return decision

    def replay_file(self):
        path = self.tmp_path / "replay.csv"
        if not path.exists():
            rows = ["ts,soil_moisture,temp_c,humidity"]
            for second in range(SOIL_CYCLE_S):
                soil = SOIL_LOW + (SOIL_HIGH - SOIL_LOW) * abs(2 * second / SOIL_CYCLE_S - 1)
                rows.append(f"{1_760_000_000 + second},{soil:.2f},20.0,60.0")
            path.write_text(chr(10).join(rows) + chr(10), encoding="utf-8")
        return str(path)

    def add_fleet(self, edge):
        env = {
            "PLACEMENT": self.placement,
            "EDGE_ID": edge,
            "MQTT_HOST": FOG_HOST,
            "DEVICES": str(self.devices),
            "SENSOR_INTERVAL_S": "1",
            "SEED": "11",
            "RUN_ID": "run1",
            "VSENSORS_MODE": "replay",
            "REPLAY_PATH": self.replay_file(),
            "LABELS_PATH": str(self.tmp_path / f"labels-{edge}.csv"),
        }
        env.update(self.extra.get("vsensors", {}))
        settings = load_settings(env)
        series = load_esp32(settings.replay_path)
        fleet = Fleet(settings, self._client(settings.mqtt), clock=self.clock, series=series)
        fleet.start()
        self.fleets.append(fleet)
        return fleet

    def tick_services(self):
        for gateway in self.gateways:
            gateway.tick()
        for decision in self.decisions:
            decision.tick()
            decision.publisher.tick()

    def run(self, seconds, readings=True, until=None):
        for _ in range(round(seconds / STEP_S)):
            self.clock.advance(STEP_S)
            for fleet in self.fleets:
                if readings:
                    fleet.step()
                else:
                    fleet.run_timers()
            self.tick_services()
            if until is not None and until():
                return True
        return False

    def settle(self, seconds=5):
        self.run(seconds, readings=False)

    def finish(self):
        for fleet in self.fleets:
            fleet.labels.close()
        for gateway in self.gateways:
            gateway.publisher.close()
            if gateway.sync is not None:
                gateway.sync.publisher.close()
        for decision in self.decisions:
            decision.publisher.close()

    def upstream(self):
        return self.gateways[0].target

    def forwarder(self):
        forwarders = [gateway for gateway in self.gateways if gateway.sync is not None]
        assert len(forwarders) <= 1
        return forwarders[0] if forwarders else None

    def readings_published(self):
        return [m.json() for m in self.fog.messages("raw/agri/+/sensors/+")]

    def accepted(self):
        return Counter(msg_id for decision in self.decisions for msg_id in decision.accepted)

    def commands(self):
        return [m.json() for m in self.decision_broker.messages("agri/cmd/+")]

    def command_messages(self):
        return self.decision_broker.messages("agri/cmd/+")

    def results(self):
        return self.decision_broker.payloads(f"agri/results/{self.placement}")

    def decision_total(self, name, **labels):
        return sum(decision.metrics.value(name, **labels) for decision in self.decisions)

    def gateway_total(self, name, **labels):
        return sum(gateway.metrics.value(name, **labels) for gateway in self.gateways)

    def check_chain(self, expected_readings=None, allow_timeouts=False):
        published = self.readings_published()
        ids = [r["msg_id"] for r in published]
        assert ids and len(ids) == len(set(ids))
        expected = set(ids) if expected_readings is None else set(expected_readings)
        accepted = self.accepted()
        assert set(accepted) == expected
        assert all(count == 1 for count in accepted.values())

        commands = self.commands()
        distinct_commands = {c["msg_id"] for c in commands}
        assert commands, "the scenario must produce commands"
        assert len(commands) == len(distinct_commands)
        assert distinct_commands <= expected
        readings_by_id = {r["msg_id"]: r for r in published}

        results = self.results()
        result_ids = [r["msg_id"] for r in results]
        assert len(result_ids) == len(set(result_ids))
        assert set(result_ids) <= distinct_commands
        if allow_timeouts:
            assert len(result_ids) + self.decision_total("decision_ack_timeouts_total") == len(commands)
        else:
            assert set(result_ids) == distinct_commands
            assert self.decision_total("decision_ack_timeouts_total") == 0

        commands_by_id = {c["msg_id"]: c for c in commands}
        confirmations = {m["msg_id"]: m for m in self.decision_broker.payloads("agri/actuator/+")}
        for result in results:
            schema.validate("results", result)
            assert result["arch"] == self.placement and result["profile"] == "rural"
            assert result["devices"] == self.devices * len(self.edges)
            reading = readings_by_id[result["msg_id"]]
            assert result["t_sensor"] == reading["ts"]
            assert result["t_decision"] == commands_by_id[result["msg_id"]]["ts"]
            assert result["t_actuator"] == confirmations[result["msg_id"]]["ts"]
            assert result["t_sensor"] <= result["t_decision"] <= result["t_actuator"]

    def check_routing(self):
        delivered = self.fog.messages("raw/agri/+/cmd/+")
        assert delivered
        for message in delivered:
            edge, device = message.topic.split("/")[2], message.topic.split("/")[4]
            assert device.startswith(f"vs-{edge}-")
            assert message.json()["msg_id"].split(".")[1] == device
        for message in self.fog.messages("raw/#"):
            assert message.sender.startswith(("vsensors-", "gateway-"))
        for fleet in self.fleets:
            assert not [m for m in self.fog.messages("agri/#") if m.sender == fleet.client.client_id]
        assert self.cloud.messages("raw/#") == []
        if self.placement == "cloud":
            assert self.fog.messages("agri/#") == []
            assert len(self.cloud.messages("agri/sensors/+")) >= len(self.accepted())
        else:
            assert [m for m in self.cloud.messages() if not (self.sync and m.topic.startswith("sync/"))] == []
            assert self.fog.messages("agri/results/edge") or self.fog.messages("agri/results/fog")


@pytest.fixture
def make_testbed(tmp_path):
    created = []

    def factory(placement, **options):
        testbed = Testbed(placement, tmp_path, **options)
        created.append(testbed)
        return testbed

    yield factory
    for testbed in created:
        testbed.finish()
