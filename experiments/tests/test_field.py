from __future__ import annotations

import ast
import base64
import csv
import gzip
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from agri_common import schema
from agri_common.testing import FakeBroker
from agri_exp import cli, field_cli, prom
from agri_exp.capture import BrokerCapture
from agri_exp.field_collect import ACTUATOR_COLUMNS, EDGE_SUMMARY_S, EVENT_COLUMNS, FAULT_COLUMNS, FIELD_TOPICS, POWER_COLUMNS, READING_COLUMNS, READING_INTERVAL_S, TRAFFIC_COLUMNS, WAN_COUNTER_COLUMNS, expected_readings, fault_events, id_parts, parse_fault_stdout, read_field_messages
from agri_exp.field_env import HUB, build_field_env
from agri_exp.field_matrix import build_field_matrix, is_field_matrix, load_field_matrix
from agri_exp.field_orchestrator import FIELD_PHASES, FieldOrchestrator
from agri_exp.matrix import RE_RUN_ID, MatrixError
from agri_exp.orchestrator import CampaignAbort, Clock
from agri_exp.remote import CommandError, Result, SshExecutor
from conftest import CHRONY_OK, REPO

EXPERIMENTS = Path(__file__).resolve().parents[1]
MATRICES = EXPERIMENTS / "matrices"
CLEAR = {"connected": False, "brokers": {"fog": False, "cloud": False, "hub": False}}
START = 1_790_000_000.0
TICK_S = 10.0


def env_data(tmp_path, **changes):
    data = {
        "inventory": str(REPO / "infra" / "inventory.yml"),
        "wifi_if": "wlan0",
        "panel_internal_url": "http://127.0.0.1:8081/api/internal/broker-state",
        "brokers": {"hub": {"user": "monitor"}, "cloud": {"user": "orchestrator"}},
    }
    data.update(changes)
    return data


def matrix_of(**factors):
    chosen = {"arch": ["fog"], "tls": [False]}
    chosen.update(factors)
    return build_field_matrix(
        {
            "name": "unit",
            "target": "field",
            "seed": 3,
            "defaults": {"timing": {"warmup_s": 30, "measure_s": 100, "outage_at_s": 30, "recovery_s": 40, "drain_s": 10, "cooldown_s": 5, "overhead_s": 10}},
            "experiments": [{"name": "unit", "factors": chosen}],
        }
    )


class FieldClock(Clock):
    def __init__(self, bed):
        self.current = START
        self.bed = bed

    def now(self):
        return self.current

    def sleep(self, seconds):
        remaining = seconds
        while remaining > 0:
            step = min(TICK_S, remaining)
            self.current += step
            remaining -= step
            self.bed.tick()


class FaultHandle:
    def __init__(self, bed, kind, seconds):
        self.bed = bed
        self.kind = kind
        self.seconds = seconds

    def wait(self, timeout_s):
        bed = self.bed
        down = bed.clock.now()
        bed.fault_active = self.kind
        bed.clock.sleep(self.seconds)
        bed.fault_active = None
        if bed.fault_result is not None:
            return bed.fault_result
        return Result(0, f"fault={self.kind} state=down ts={down:.3f}\nfault={self.kind} state=up ts={down + self.seconds + 0.25:.3f}\n", "")


class Bed:
    dry_run = False

    def __init__(self, brokers):
        self.brokers = brokers
        self.clock = FieldClock(self)
        self.log = []
        self.states = []
        self.panel = [CLEAR]
        self.arch = None
        self.flashed_arch = None
        self.flashed_tls = None
        self.up = False
        self.fault_active = None
        self.fault_result = None
        self.seq = 0
        self.fail_on = {}
        self.state_rc = 0
        self.wifi = 1000
        self.wan_row = True
        self.emit_rule = True
        self.cfg = {}
        self.stimulus = False
        self.ignore_config = None
        self.configs = []
        self.txpower = None
        self.txpower_rc = 0
        self.txpower_ignored = False
        self.auto_rc = 0
        self.auto_dbm = 22.0
        self.revert_txpower_at = None
        self.station_rc = 0
        self.stations = {"n1": "aa:bb:cc:dd:ee:01", "n2": "aa:bb:cc:dd:ee:02"}
        self.retries = 0

    def n1_rssi(self):
        return -55.0 if self.txpower is None else -78.0

    def station_text(self):
        lines = []
        for node, mac in self.stations.items():
            signal = -48 if node == "n1" else -51
            lines += [
                f"Station {mac} (on wlan0)",
                "\tinactive time:\t120 ms",
                f"\trx packets:\t{self.retries * 3}",
                f"\ttx packets:\t{self.retries * 2}",
                f"\ttx retries:\t{self.retries}",
                "\ttx failed:\t1",
                f"\tsignal:  \t{signal} [{signal - 2}, {signal - 3}] dBm",
                f"\tsignal avg:\t{signal - 1} [{signal - 3}, {signal - 4}] dBm",
                "\ttx bitrate:\t65.0 MBit/s MCS 7",
            ]
        return "\n".join(lines) + "\n"

    def iw(self, argv):
        if argv[3:5] == ("set", "txpower"):
            if argv[5] == "auto":
                if self.auto_rc:
                    return Result(self.auto_rc, "", "command failed: Device or resource busy (-16)")
                self.txpower = None
                return Result(0)
            if self.txpower_rc:
                return Result(self.txpower_rc, "", "command failed: Operation not supported (-95)")
            if not self.txpower_ignored:
                self.txpower = int(argv[6]) / 100
            return Result(0)
        if argv[3] == "info":
            dbm = self.auto_dbm if self.txpower is None else self.txpower
            lines = ["Interface wlan0", "\tifindex 3", "\ttype AP", "\tssid agri-field", "\tchannel 6 (2437 MHz), width: 20 MHz, center1: 2437 MHz", f"\ttxpower {dbm:.2f} dBm"]
            return Result(0, "\n".join(lines) + "\n")
        if argv[3:5] == ("station", "dump"):
            self.retries += 50
            return Result(self.station_rc, "" if self.station_rc else self.station_text(), "command failed: Operation not permitted (-1)" if self.station_rc else "")
        raise AssertionError(f"unexpected iw command: {argv}")

    def texts(self):
        return [command.shell() for command in self.log]

    def on_cloud(self):
        return self.flashed_arch == "cloud"

    def beat(self, node, now, rssi):
        message = {"node": node, "ts": now, "wan_state": "up", "queue_len": 0, "uptime_s": 9.0, "buffer_len": 0, "wifi_rssi": rssi}
        if self.flashed_arch is not None:
            message.update(arch=self.flashed_arch, tls=bool(self.flashed_tls))
        if self.cfg.get(node):
            message["cfg"] = self.cfg[node]
        return message

    def configure(self, argv):
        device = argv[2]
        options = dict(zip(argv[3::2], argv[4::2]))
        cfg = f"{abs(hash((device, tuple(argv)))) % 16 ** 12:012x}"
        self.configs.append({"device": device, **options})
        if self.ignore_config is None:
            self.flashed_arch = options["--arch"]
            self.flashed_tls = options["--tls"] == "on"
            self.cfg[device] = cfg
            if device == "n1":
                self.stimulus = "--stimulus" in options
        else:
            self.flashed_arch, self.flashed_tls = self.ignore_config
        return Result(0, f"device={device} cfg={cfg}\npayload={{}}\n")

    def tick(self):
        if self.revert_txpower_at is not None and self.clock.now() >= self.revert_txpower_at:
            self.txpower = None
        if not self.up or self.fault_active == "hub":
            return
        now = round(self.clock.now(), 3)
        upward = self.brokers["10.20.0.11"] if self.on_cloud() else self.brokers["10.30.0.2"]
        hub = self.brokers["10.30.0.2"]
        arch = self.flashed_arch
        self.seq += 1
        reading_id = f"n1.7.{int(now)}.{self.seq}"
        reading = {"device_id": "n1", "arch": arch, "ts": now, "soil_moisture": 25.0, "source": "esp32", "msg_id": reading_id, "soil_moisture_30": 30.0, "soil_temp_c": 18.0}
        if self.stimulus:
            reading.update(stimulus=True, probe_moisture=41.5, probe_raw=2453, probe_raw_30=2400)
        upward.inject("agri/sensors/n1", reading)
        self.seq += 1
        upward.inject("agri/power/n1", {"device_id": "n1", "ts": now, "arch": arch, "tls": self.flashed_tls, "current_ma": 80.0, "voltage_v": 5.0, "power_mw": 400.0, "msg_id": f"n1.7.{int(now)}.{self.seq}.p"})
        if self.fault_active != "node":
            upward.inject("agri/sensors/n2", {"device_id": "n2", "arch": arch, "ts": now, "temp_c": 20.0, "humidity": 55.0, "source": "esp32", "msg_id": f"n2.3.{int(now)}.{self.seq}", "lux": 900.0})
            upward.inject("agri/status/n2", self.beat("n2", now, -60.0))
        upward.inject("agri/status/n1", self.beat("n1", now, self.n1_rssi()))
        if self.emit_rule and self.seq % 4 == 2:
            upward.inject("agri/actuator/n1", {"device_id": "n1", "arch": arch, "ts": round(now + 0.5, 3), "action": "open", "reason": "threshold", "decision_ms": 1.5, "msg_id": reading_id})
            if arch != "edge":
                upward.inject(f"agri/results/{arch}", {"msg_id": reading_id, "arch": arch, "profile": "clear", "devices": 1, "t_sensor": now, "t_decision": round(now + 0.2, 3), "t_actuator": round(now + 0.5, 3)})
        if self.fault_active == "node":
            hub.inject("agri/status/nodewatch", {"node": "nodewatch", "ts": now, "wan_state": "up", "queue_len": 0, "event": "node_lost", "target": "n2"})

    def _answer(self, command):
        text = command.shell()
        for fragment, result in self.fail_on.items():
            if fragment in text:
                return result
        argv = command.argv
        if argv[0] == "sh" and "base64" in argv[2]:
            if self.state_rc:
                return Result(self.state_rc, "", "tunnel down")
            self.states.append(json.loads(base64.b64decode(argv[4])))
            return Result(0)
        if argv[0] == "curl":
            answer = self.panel.pop(0) if len(self.panel) > 1 else self.panel[0]
            return answer if isinstance(answer, Result) else Result(0, json.dumps(answer))
        if "switch-mode.sh" in text:
            self.arch = argv[2]
            if "--no-up" not in argv:
                self.up = True
            return Result(0)
        if "switch-placement.sh" in text:
            return Result(0)
        if "node-config.sh" in text:
            return self.configure(argv)
        if "compose.sh" in text or "stop-services.sh" in text:
            self.up = False
            return Result(0)
        if "wan-counter.sh" in text:
            if "stop" in argv and self.wan_row:
                row = f"{argv[2]},1.0,2.0,203.0.113.10,8883,5000,700,50,40,120,9000"
                return Result(0, ",".join(WAN_COUNTER_COLUMNS) + "\n" + row + "\n")
            return Result(0 if "start" in argv else 1)
        if argv[0] == "iw":
            return self.iw(argv)
        if argv[0] == "cat" and argv[1].endswith("agri-field.conf"):
            hosts = [f"dhcp-host={mac},192.168.50.{10 + index},{node}" for index, (node, mac) in enumerate(self.stations.items())]
            return Result(0, "\n".join(["port=0", "interface=wlan0", *hosts]) + "\n")
        if argv[0] == "cat":
            self.wifi += 500
            return Result(0, f"{self.wifi}\n{self.wifi * 2}\n")
        if argv[0] == "chronyc":
            return Result(0, CHRONY_OK)
        if argv[0] == "git":
            return Result(0, "0123456789012345678901234567890123456789 2026-11-01T00:00:00+00:00\n")
        if argv[0] == "docker":
            return Result(0, "agri-hub-mosquitto-1 eclipse-mosquitto:2.0\n")
        if argv[0] == "pkill":
            return Result(0)
        raise AssertionError(f"unexpected command: {text}")

    def run(self, command):
        self.log.append(command)
        result = self._answer(command)
        if command.check and result.rc != 0:
            raise CommandError(command, result)
        return result

    def start(self, command):
        self.log.append(command)
        return FaultHandle(self, command.argv[1], int(command.argv[2]))


class Rig:
    def __init__(self, tmp_path, **env_changes):
        self.env = build_field_env(env_data(tmp_path, **env_changes), EXPERIMENTS)
        self.brokers = {broker.host: FakeBroker(name) for name, broker in self.env.brokers.items()}
        self.bed = Bed(self.brokers)
        self.prompts = []
        self.output = []
        self.campaign_dir = tmp_path / "campaign"
        self.unreachable = set()

    def client_factory(self, settings):
        return self.brokers[settings.host].client(settings.client_id, settings.clean_session, connected=settings.host not in self.unreachable)

    def operator(self, text):
        self.prompts.append(text)
        self.bed.flashed_arch = self.flash_arch or self.bed.flashed_arch
        self.bed.flashed_tls = self.flash_tls if self.flash_tls is not None else self.bed.flashed_tls
        return ""

    flash_arch = None
    flash_tls = None
    channel = "mqtt"

    def orchestrator(self, matrix, state=None):
        capture = BrokerCapture(self.env, client_factory=self.client_factory, clock=self.bed.clock.now, connect_wait_s=0, log=self.output.append)
        return FieldOrchestrator(self.env, matrix, self.bed, capture, campaign_dir=self.campaign_dir, state=state, clock=self.bed.clock, out=self.output.append, operator=self.operator, config_channel=self.channel)

    def run_single(self, matrix, flash=None):
        condition = matrix.conditions[0]
        self.flash_arch, self.flash_tls = flash if flash else (condition.arch, condition.tls)
        if flash and self.channel == "mqtt":
            self.bed.ignore_config = flash
        status = self.orchestrator(matrix).run_one(condition, 1)
        run_dir = self.campaign_dir / condition.run_id
        return status, run_dir, json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_f1_counts_hold():
    matrix = load_field_matrix(MATRICES / "field-f1.yml")
    assert len(matrix.conditions) == 27
    assert matrix.condition_count() == 9
    normal = [c for c in matrix.conditions if c.wifi == "normal"]
    weak = [c for c in matrix.conditions if c.wifi == "weak"]
    assert len(normal) == 18 and all(c.experiment == "f1" for c in normal)
    assert {(c.arch, c.tls) for c in normal} == {(arch, tls) for arch in ("edge", "fog", "cloud") for tls in (False, True)}
    assert len(weak) == 9 and {(c.arch, c.tls, c.experiment) for c in weak} == {(arch, False, "f1_weak") for arch in ("edge", "fog", "cloud")}
    assert {c.rep for c in matrix.conditions} == {0, 1, 2}
    assert all(c.window_s() == 900 and not c.has_fault for c in matrix.conditions)


def test_f2_counts_hold():
    matrix = load_field_matrix(MATRICES / "field-f2.yml")
    assert len(matrix.conditions) == 36
    assert matrix.condition_count() == 12
    short = {(c.arch, c.fault) for c in matrix.conditions if c.fault_s == 120}
    assert short == {(arch, fault) for arch in ("edge", "fog", "cloud") for fault in ("wan", "hub", "node")}
    assert {(c.arch, c.fault) for c in matrix.conditions if c.fault_s == 600} == {(arch, "wan") for arch in ("edge", "fog", "cloud")}
    assert {c.fault_s for c in matrix.conditions} == {120, 600}
    assert {c.rep for c in matrix.conditions} == {0, 1, 2}


@pytest.mark.parametrize("name", ["field-f1.yml", "field-f2.yml"])
def test_run_ids_and_seeds(name):
    matrix = load_field_matrix(MATRICES / name)
    for condition in matrix.conditions:
        assert RE_RUN_ID.fullmatch(condition.run_id), condition.run_id
    assert len({c.seed for c in matrix.conditions}) == len(matrix.conditions)


def test_plan_spreads_repetitions_into_rounds():
    plan = load_field_matrix(MATRICES / "field-f1.yml").plan()
    reps = [c.rep for c in plan]
    assert reps == sorted(reps)
    rounds = [[c.base_key for c in plan if c.rep == rep] for rep in (0, 1, 2)]
    assert set(rounds[0]) == set(rounds[1]) == set(rounds[2])
    assert rounds[0] != rounds[1]


def test_field_matrices_are_independent_of_the_virtual_campaign():
    assert is_field_matrix(MATRICES / "field-f1.yml")
    assert is_field_matrix(MATRICES / "field-f2.yml")
    assert not is_field_matrix(MATRICES / "full.yml")
    assert not is_field_matrix(MATRICES / "pilot.yml")
    assert not is_field_matrix(MATRICES / "missing.yml")
    for name in ("field-f1.yml", "field-f2.yml"):
        assert yaml.safe_load((MATRICES / name).read_text(encoding="utf-8"))["name"] not in ("full", "pilot")


@pytest.mark.parametrize(
    "change",
    [
        {"target": "virtual"},
        {"bogus": 1},
        {"experiments": []},
        {"experiments": [{"name": "a", "factors": {"arch": ["fog"]}}]},
        {"experiments": [{"name": "a", "factors": {"arch": ["moon"], "tls": [True]}}]},
        {"experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": ["yes"]}}]},
        {"experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": [True], "fault": ["wan"]}}]},
        {"experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": [True], "fault": ["moon"], "fault_s": [10]}}]},
        {"experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": [True], "fault": ["wan"], "fault_s": [0]}}]},
        {"experiments": [{"name": "a", "factors": {"arch": ["fog", "fog"], "tls": [True]}}]},
        {"experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": [True], "profile": ["good"]}}]},
    ],
)
def test_bad_matrices_are_refused(change):
    data = {"name": "m", "target": "field", "experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": [True]}}]}
    data.update(change)
    with pytest.raises(MatrixError):
        build_field_matrix(data)


def test_env_needs_the_wifi_interface(tmp_path):
    with pytest.raises(ValueError):
        build_field_env(env_data(tmp_path, wifi_if=""), EXPERIMENTS)


def test_hub_capture_uses_the_monitor_listener_on_the_tunnel(rig):
    broker = rig.env.brokers["hub"]
    assert (broker.host, broker.port, broker.user) == ("10.30.0.2", 1883, "monitor")
    assert broker.settings().client_id == "orchestrator-hub"


def test_cloud_capture_uses_the_mgmt_address_not_the_public_one(rig):
    assert rig.env.brokers["cloud"].host == "10.20.0.11"
    assert rig.env.brokers["cloud"].tls is True


def test_monitoring_runs_its_own_commands_and_reaches_the_hub_through_the_tunnel(rig):
    executor = SshExecutor(rig.env)
    from agri_exp.remote import RemoteCmd

    hub = executor.argv(RemoteCmd(HUB, ("ls",), "x"))
    assert hub[0] == "ssh" and any("10.30.0.2" in part for part in hub)
    remote = executor.argv(RemoteCmd("cloud", ("ls",), "x"))
    assert remote[0] == "ssh" and any("10.20.0.11" in part for part in remote)
    assert executor.argv(RemoteCmd("monitoring", ("ls",), "x"))[:2] == ["sh", "-c"]


def test_dry_run_prints_hub_commands_over_the_tunnel(capsys):
    lines = []
    code = field_cli.main([str(MATRICES / "field-f1.yml"), "--dry-run", "--env", str(EXPERIMENTS / "env-field.example.yml")], out=lines.append)
    assert code == 0
    text = "\n".join(lines)
    assert "[hub 10.30.0.2]" in text
    assert "ssh -L" not in text and "127.0.0.1:1883" not in text


def test_phases_are_in_order(rig):
    status, _, meta = rig.run_single(matrix_of(fault=["wan"], fault_s=[60]))
    assert status == "ok", meta
    seen = [phase for phase in meta["phases"] if phase != "finished"]
    assert seen == list(FIELD_PHASES)


F1_FILES = {"meta.json", "power.csv", "results.csv", "traffic.csv", "readings.csv", "mqtt_hub.jsonl.gz", "mqtt_cloud.jsonl.gz"}
F2_FILES = {"meta.json", "fault.csv", "actuator.csv", "events.csv", "readings.csv", "mqtt_hub.jsonl.gz", "mqtt_cloud.jsonl.gz"}


def test_f1_run_writes_exactly_the_analysis_files(rig):
    status, run_dir, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    assert {path.name for path in run_dir.iterdir()} == F1_FILES
    assert meta["target"] == "field"
    assert meta["condition"]["tls"] is False and meta["condition"]["fault"] is None
    assert meta["window"]["seconds"] == 100
    assert meta["expected_readings"] is None


def test_f2_run_writes_exactly_the_analysis_files(rig):
    status, run_dir, meta = rig.run_single(matrix_of(fault=["wan"], fault_s=[60]))
    assert status == "ok", meta
    assert {path.name for path in run_dir.iterdir()} == F2_FILES
    assert set(meta["expected_readings"]) == {"n1", "n2"}
    assert not [text for text in rig.bed.texts() if "wan-counter.sh" in text]


def test_hub_uses_the_mode_script_and_cloud_gets_the_device_filter(rig):
    rig.run_single(matrix_of(arch=["cloud"]))
    texts = rig.bed.texts()
    hub_up = next(text for text in texts if "switch-mode.sh cloud" in text and "--wait" in text)
    assert "--metrics" in hub_up and "--tls off" in hub_up
    cloud_up = next(text for text in texts if "switch-placement.sh cloud --vm cloud" in text and "--wait" in text)
    assert "--set DEVICE_FILTER=n1" in cloud_up
    order = [index for index, text in enumerate(texts) if "--reset-state" in text]
    assert "switch-mode.sh" in texts[order[0]] and "switch-placement.sh" in texts[order[1]]
    assert texts.index(cloud_up) < texts.index(hub_up)


def test_capture_takes_power_and_status_topics(rig):
    assert "agri/power/+" in FIELD_TOPICS and "agri/sensors/+" in FIELD_TOPICS


def test_fog_results_come_from_the_results_topic(rig):
    _, run_dir, meta = rig.run_single(matrix_of())
    results = rows(run_dir / "results.csv")
    assert results
    assert float(results[0]["latency_ms"]) == 500.0
    assert meta["messages"]["primary_broker"] == "hub"
    assert meta["messages"]["edge_unjoined"] == 0


def test_edge_results_are_joined_on_msg_id_without_a_results_topic(rig):
    status, run_dir, meta = rig.run_single(matrix_of(arch=["edge"]))
    assert status == "ok", meta
    assert not [m for m in rig.brokers["10.30.0.2"].log if m.topic.startswith("agri/results/")]
    results = rows(run_dir / "results.csv")
    assert results
    readings = {row["msg_id"]: row for row in rows(run_dir / "readings.csv")}
    for row in results:
        assert row["msg_id"] in readings
        assert float(row["t_sensor"]) == float(readings[row["msg_id"]]["ts"])
        assert float(row["latency_ms"]) == 500.0
        assert float(row["t_decision"]) == pytest.approx(float(row["t_sensor"]) + 0.0015)
        assert row["arch"] == "edge"
    assert meta["messages"]["edge_unjoined"] == 0


def test_device_stop_is_not_a_result(tmp_path):
    run_dir = tmp_path
    now = START
    records = [
        ("agri/actuator/n1", {"device_id": "n1", "arch": "edge", "ts": now, "action": "close", "reason": "threshold", "decision_ms": 0.0, "msg_id": "n1.7.1.5.max_run"}),
        ("agri/actuator/n1", {"device_id": "n1", "arch": "edge", "ts": now, "action": "open", "reason": "threshold", "decision_ms": 1.0, "msg_id": "n1.7.1.6"}),
    ]
    with (run_dir / "mqtt_hub.jsonl").open("w", encoding="utf-8") as stream:
        for topic, message in records:
            stream.write(json.dumps({"rx_ts": now, "topic": topic, "payload": json.dumps(message)}) + "\n")
    messages = read_field_messages(run_dir, "r", "edge", ("hub",))
    assert messages.results.rows == []
    assert messages.edge_unjoined == 1


def test_cloud_mode_reads_the_cloud_broker_first(rig):
    status, run_dir, meta = rig.run_single(matrix_of(arch=["cloud"]))
    assert status == "ok", meta
    assert meta["messages"]["primary_broker"] == "cloud"
    assert set(meta["messages"]["power"]["per_broker"]) == {"cloud"}
    assert rows(run_dir / "power.csv")


def test_readings_hold_the_values_as_received(rig):
    _, run_dir, _ = rig.run_single(matrix_of())
    readings = rows(run_dir / "readings.csv")
    n1 = [row for row in readings if row["device_id"] == "n1"]
    n2 = [row for row in readings if row["device_id"] == "n2"]
    assert n1 and n2
    assert {row["soil_moisture_30"] for row in n1} == {"30.0"}
    assert {row["humidity"] for row in n2} == {"55.0"}
    assert {row["pressure_hpa"] for row in n1} == {""}


def test_readings_keep_their_columns_and_leave_unsent_fields_empty(rig):
    _, run_dir, _ = rig.run_single(matrix_of())
    with (run_dir / "readings.csv").open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == READING_COLUMNS
        readings = list(reader)
    n1 = [row for row in readings if row["device_id"] == "n1"]
    n2 = [row for row in readings if row["device_id"] == "n2"]
    assert {(row["temp_c"], row["humidity"]) for row in n1} == {("", "")}
    assert {row["soil_moisture"] for row in n2} == {""}
    assert {row["soil_moisture"] for row in n1} == {"25.0"}


def test_raw_capture_keeps_the_original_values(rig):
    _, run_dir, _ = rig.run_single(matrix_of())
    with gzip.open(run_dir / "mqtt_hub.jsonl.gz", "rt", encoding="utf-8") as stream:
        lines = [json.loads(line) for line in stream]
    assert any(line["topic"] == "agri/sensors/n2" and json.loads(line["payload"])["humidity"] == 55.0 for line in lines)


def test_msg_id_parts():
    assert id_parts("n1.7.1790000000.12") == {"boot": "7", "seq": "12", "cause": "rule"}
    assert id_parts("n1.7.1790000000.12.p") == {"boot": "7", "seq": "12", "cause": "p"}
    assert id_parts("n1.7.1790000000.12.no_flow")["cause"] == "no_flow"
    assert id_parts("weird")["seq"] == ""


def test_traffic_row_keeps_tunnel_and_cloud_apart(rig):
    _, run_dir, meta = rig.run_single(matrix_of())
    row = rows(run_dir / "traffic.csv")[0]
    assert row["wan_tx_bytes"] == "5000" and row["wan_rx_bytes"] == "700"
    assert row["wan_messages"] == "120" and row["mgmt_bytes"] == "9000"
    assert row["wifi_tx_bytes"] == "500" and row["wifi_rx_bytes"] == "1000"
    assert float(row["ts_start"]) == meta["window"]["start"] and float(row["ts_end"]) == meta["window"]["end"]


def test_counter_runs_around_the_window(rig):
    rig.run_single(matrix_of())
    texts = rig.bed.texts()
    start = next(i for i, text in enumerate(texts) if "wan-counter.sh start" in text)
    stop = next(i for i, text in enumerate(texts) if "wan-counter.sh stop" in text)
    assert start < stop
    assert texts[start].startswith("sudo -n")


def test_missing_wan_row_is_a_gap(rig):
    rig.bed.wan_row = False
    status, _, meta = rig.run_single(matrix_of())
    assert status == "incomplete"
    assert [gap["kind"] for gap in meta["gaps"]] == ["wan_counter"]
    assert not (rig.campaign_dir / "unit-fog-tls0-k00" / "traffic.csv").exists()


def test_unreadable_wifi_is_a_gap(rig):
    rig.bed.fail_on["/sys/class/net"] = Result(1, "", "no")
    status, _, meta = rig.run_single(matrix_of())
    assert status == "incomplete"
    assert {gap["kind"] for gap in meta["gaps"]} == {"wifi_counters"}


@pytest.mark.parametrize("flash", [("edge", False), ("fog", True)])
def test_wrong_firmware_makes_the_run_invalid(rig, flash):
    rig.channel = "flash"
    status, _, meta = rig.run_single(matrix_of(), flash=flash)
    assert status == "invalid"
    assert "firmware not as planned" in meta["error"]
    assert meta["firmware_check"]["status"] == "fail"


@pytest.mark.parametrize("stuck", [("edge", False), ("fog", True)])
def test_node_that_keeps_another_configuration_makes_the_run_invalid_before_the_window(rig, stuck):
    status, run_dir, meta = rig.run_single(matrix_of(), flash=stuck)
    assert status == "invalid"
    assert meta["error"].startswith("configuration not applied")
    assert meta["window"] is None
    assert "measure" not in meta["phases"]
    assert not (run_dir / "traffic.csv").exists()


def test_correct_firmware_passes_the_check(rig):
    _, _, meta = rig.run_single(matrix_of(tls=[True]))
    check = meta["firmware_check"]
    assert check["status"] == "pass"
    assert check["n1_tls"] == [True] and check["n1_arch"] == ["fog"] and check["n2_arch"] == ["fog"]


def test_silent_nodes_cannot_confirm_the_configuration(rig):
    rig.bed.tick = lambda: None
    status, _, meta = rig.run_single(matrix_of())
    assert status == "invalid"
    assert "n1: no heartbeat after the configuration" in meta["error"]
    assert "n2: no heartbeat after the configuration" in meta["error"]


def test_silent_nodes_are_a_gap(rig):
    rig.channel = "flash"
    rig.bed.tick = lambda: None
    status, _, meta = rig.run_single(matrix_of())
    assert status == "incomplete"
    assert [gap["kind"] for gap in meta["gaps"]] == ["node_missing"]
    assert any("no result records" in warning for warning in meta["warnings"])


def test_reflash_is_asked_only_when_mode_or_tls_changes(rig):
    rig.channel = "flash"
    matrix = build_field_matrix(
        {
            "name": "u", "target": "field", "seed": 1, "randomize": False,
            "defaults": {"repetitions": 2, "timing": {"warmup_s": 30, "measure_s": 20, "drain_s": 1, "cooldown_s": 1}},
            "experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": [False]}}, {"name": "b", "factors": {"arch": ["edge"], "tls": [False]}}],
        }
    )
    orchestrator = rig.orchestrator(matrix)
    plan = [c for c in matrix.plan() if c.rep == 0]
    rig.flash_arch, rig.flash_tls = plan[0].arch, False
    orchestrator.run_one(plan[0], 1)
    assert len(rig.prompts) == 1
    assert f"AGRI_MODE={plan[0].arch} pio run -e field-tls-off" in rig.prompts[0]
    orchestrator.run_one(matrix.by_run_id()[plan[0].run_id.replace("-k00", "-k01")], 2)
    assert len(rig.prompts) == 1
    rig.flash_arch = plan[1].arch
    orchestrator.run_one(plan[1], 3)
    assert len(rig.prompts) == 2
    assert f"AGRI_MODE={plan[1].arch}" in rig.prompts[1]


def test_no_operator_stops_the_campaign(rig):
    def nobody(text):
        raise EOFError

    rig.channel = "flash"
    rig.operator = nobody
    with pytest.raises(CampaignAbort):
        matrix = matrix_of()
        rig.orchestrator(matrix).run_one(matrix.conditions[0], 1)


def test_wan_fault_records_times_and_state(rig):
    status, run_dir, meta = rig.run_single(matrix_of(arch=["cloud"], fault=["wan"], fault_s=[60]))
    assert status == "ok", meta
    fault = rows(run_dir / "fault.csv")[0]
    assert (fault["fault"], fault["target"], fault["requested_s"], fault["exit_code"]) == ("wan", "hub", "60", "0")
    assert float(fault["end_ts"]) - float(fault["start_ts"]) == pytest.approx(60.25)
    assert meta["fault"]["duration_s"] == 60.25
    assert any(state["phase"] == "outage" and state["wan_state"] == "down" for state in rig.bed.states)
    assert any("fault.sh wan 60" in text and text.startswith("sudo -n") for text in rig.bed.texts())


def test_hub_fault_keeps_wan_state_up(rig):
    rig.run_single(matrix_of(fault=["hub"], fault_s=[60]))
    state = next(item for item in rig.bed.states if item["phase"] == "outage")
    assert state["wan_state"] == "up"


def test_node_fault_asks_the_operator_and_nodewatch_events_arrive(rig):
    status, run_dir, meta = rig.run_single(matrix_of(fault=["node"], fault_s=[60]))
    assert status == "ok", meta
    assert any("Cut the power of N2" in text for text in rig.prompts)
    assert any("Restore the power of N2" in text for text in rig.prompts)
    assert meta["fault"]["operator_restore_ts"] is not None
    fault = rows(run_dir / "fault.csv")[0]
    assert fault["target"] == "n2"
    events = rows(run_dir / "events.csv")
    assert events and (events[0]["node"], events[0]["event"], events[0]["target"]) == ("nodewatch", "node_lost", "n2")


@pytest.mark.parametrize(
    "code,status",
    [(1, "failed"), (3, "failed"), (143, "failed"), (124, "failed")],
)
def test_fault_errors_fail_the_run(rig, code, status):
    rig.bed.fault_result = Result(code, "", "broken")
    got, _, meta = rig.run_single(matrix_of(fault=["wan"], fault_s=[30]))
    assert got == status
    assert meta["error"]


def test_fault_not_restored_stops_the_campaign(rig):
    rig.bed.fault_result = Result(4, "", "broken")
    matrix = matrix_of(fault=["wan"], fault_s=[30])
    rig.flash_arch, rig.flash_tls = "fog", False
    report = rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert report.aborted and "exit 4" in report.aborted


def test_fault_without_times_is_a_gap(rig):
    rig.bed.fault_result = Result(0, "nothing useful\n", "")
    status, _, meta = rig.run_single(matrix_of(fault=["wan"], fault_s=[30]))
    assert status == "incomplete"
    assert [gap["kind"] for gap in meta["gaps"]] == ["fault_times"]


def test_parse_fault_stdout():
    assert parse_fault_stdout("x\nfault=hub state=down ts=1.5\nfault=hub state=up ts=9.25\n") == {"down_ts": 1.5, "up_ts": 9.25}
    assert parse_fault_stdout("") == {"down_ts": None, "up_ts": None}


def test_panel_state_is_pushed_to_monitoring_before_the_measurement(rig):
    rig.run_single(matrix_of())
    phases = [state["phase"] for state in rig.bed.states]
    assert phases[0] == "versions"
    assert "measure" in phases and IDLE_NOT_IN(phases)
    writes = [command for command in rig.bed.log if command.vm == "monitoring" and command.argv[0] == "sh"]
    assert writes
    assert writes[0].argv[-1].endswith("experiments/state/current.json")
    measure = next(state for state in rig.bed.states if state["phase"] == "measure")
    for key in ("run_id", "family", "condition", "round", "phase_started_at", "phase_ends_at", "done", "total", "eta_s", "placement", "profile", "wan_state", "updated_at"):
        assert key in measure, key


def IDLE_NOT_IN(phases):
    return "idle" not in phases


def test_campaign_is_never_idle_between_runs_and_idle_around_them(rig):
    matrix = build_field_matrix(
        {
            "name": "u", "target": "field", "seed": 1, "randomize": False,
            "defaults": {"repetitions": 2, "timing": {"warmup_s": 30, "measure_s": 20, "drain_s": 1, "cooldown_s": 1}},
            "experiments": [{"name": "a", "factors": {"arch": ["fog"], "tls": [False]}}],
        }
    )
    rig.flash_arch, rig.flash_tls = "fog", False
    report = rig.orchestrator(matrix).run([c.run_id for c in matrix.plan()])
    assert not report.aborted
    phases = [state["phase"] for state in rig.bed.states]
    assert phases[0] == "idle" and phases[-1] == "idle"
    assert "idle" not in phases[1:-1]


def test_panel_check_asks_through_monitoring_and_needs_the_hub(rig):
    _, _, meta = rig.run_single(matrix_of())
    assert meta["panel_check"]["status"] == "clear"
    assert meta["panel_check"]["brokers"]["hub"] is False
    curl = next(command for command in rig.bed.log if command.argv[0] == "curl")
    assert curl.vm == "monitoring"
    assert curl.argv[-1] == "http://127.0.0.1:8081/api/internal/broker-state"


def test_panel_on_the_hub_broker_makes_the_run_invalid(rig):
    rig.bed.panel = [{"connected": True, "brokers": {"fog": False, "cloud": False, "hub": True}}]
    status, _, meta = rig.run_single(matrix_of())
    assert status == "invalid"
    assert "panel holds a broker connection" in meta["error"]
    assert meta["panel_check"]["status"] == "connected"
    assert meta["panel_check"]["attempts"] == 5


def test_panel_hub_flag_alone_is_enough(rig):
    rig.bed.panel = [{"connected": False, "brokers": {"fog": False, "cloud": False, "hub": True}}]
    assert rig.run_single(matrix_of())[0] == "invalid"


def test_panel_that_closes_within_the_retries_is_clear(rig):
    rig.bed.panel = [{"connected": True, "brokers": {"hub": True}}, CLEAR]
    status, _, meta = rig.run_single(matrix_of())
    assert status == "ok", meta
    assert meta["panel_check"]["attempts"] == 2


@pytest.mark.parametrize(
    "answer",
    [
        Result(7, "", "curl: connection refused"),
        Result(0, "not json"),
        {"connected": False, "brokers": {"fog": False, "cloud": False}},
    ],
)
def test_panel_that_cannot_show_the_hub_makes_the_run_invalid(rig, answer):
    rig.bed.panel = [answer]
    status, _, meta = rig.run_single(matrix_of())
    assert status == "invalid"
    assert "non-interference cannot be shown" in meta["error"]


def test_empty_panel_url_is_recorded_as_skipped(tmp_path):
    rig = Rig(tmp_path, panel_internal_url="")
    status, _, meta = rig.run_single(matrix_of())
    assert status == "ok"
    assert meta["panel_check"]["status"] == "skipped"
    assert not [command for command in rig.bed.log if command.argv[0] == "curl"]


def test_failed_state_push_only_warns_and_the_panel_check_decides(rig):
    rig.bed.state_rc = 255
    status, _, meta = rig.run_single(matrix_of())
    assert status == "ok"
    assert meta["panel_state_failures"] > 0
    assert any("panel state not written" in line for line in rig.output)


def test_interrupt_stops_the_fault_and_the_counter(rig):
    matrix = matrix_of(fault=["wan"], fault_s=[30])
    rig.flash_arch, rig.flash_tls = "fog", False
    original = rig.bed.start

    def interrupted(command):
        rig.bed.log.append(command)
        raise KeyboardInterrupt

    rig.bed.start = interrupted
    report = rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert report.interrupted == matrix.conditions[0].run_id
    texts = rig.bed.texts()
    assert any("compose.sh --vm hub stop" in text for text in texts)
    assert rig.bed.states[-1]["phase"] == "idle"
    assert json.loads((rig.campaign_dir / matrix.conditions[0].run_id / "meta.json").read_text(encoding="utf-8"))["status"] == "interrupted"
    assert original


def test_index_has_field_columns(rig):
    rig.run_single(matrix_of(arch=["edge"], tls=[True], fault=["hub"], fault_s=[60]))
    row = rows(rig.campaign_dir / "index.csv")[0]
    assert (row["arch"], row["tls"], row["fault"], row["fault_s"], row["status"]) == ("edge", "true", "hub", "60", "ok")


def test_meta_has_what_the_panel_reads(rig):
    _, _, meta = rig.run_single(matrix_of())
    condition = meta["condition"]
    for key in ("experiment", "rep", "arch", "profile", "devices", "outage_s", "store_forward"):
        assert key in condition
    assert meta["clock_offset"]["max_abs_offset_ms"] is not None
    assert "finished" in meta["phases"]


def test_status_messages_stay_valid_for_the_schema(rig):
    rig.run_single(matrix_of(fault=["node"], fault_s=[30]))
    for message in rig.brokers["10.30.0.2"].messages("agri/status/+"):
        schema.parse("status", message.payload)


@pytest.mark.parametrize("name,runs,conditions", [("field-f1.yml", 27, 9), ("field-f2.yml", 36, 12)])
def test_run_py_dispatches_field_matrices_to_the_dry_run(tmp_path, name, runs, conditions):
    lines = []
    code = cli.main([str(MATRICES / name), "--dry-run", "--data", str(tmp_path), "--env", str(EXPERIMENTS / "env-field.example.yml"), "--detail", "0"], out=lines.append)
    assert code == 0
    assert f"runs: {runs}" in lines
    assert f"conditions: {conditions}" in lines
    assert not list(tmp_path.iterdir())


def test_dry_run_prints_commands_and_touches_nothing(tmp_path):
    lines = []
    code = cli.main([str(MATRICES / "field-f2.yml"), "--dry-run", "--data", str(tmp_path), "--env", str(EXPERIMENTS / "env-field.example.yml")], out=lines.append)
    assert code == 0
    text = "\n".join(lines)
    assert "curl -fsS" in text and "fault.sh" in text
    assert "field/switch-mode.sh" in text
    assert not list(tmp_path.iterdir())


def test_interrupted_f1_stops_the_counter(rig):
    matrix = matrix_of()
    rig.flash_arch, rig.flash_tls = "fog", False
    original = rig.bed.run

    def interrupting(command):
        if command.argv[0] == "cat" and rig.bed.wifi > 1000:
            rig.bed.log.append(command)
            raise KeyboardInterrupt
        return original(command)

    rig.bed.run = interrupting
    report = rig.orchestrator(matrix).run([matrix.conditions[0].run_id])
    assert report.interrupted
    assert any("wan-counter.sh stop" in text for text in rig.bed.texts())


def test_list_needs_no_environment(tmp_path):
    lines = []
    assert cli.main([str(MATRICES / "field-f1.yml"), "--list", "--env", str(tmp_path / "none.yml")], out=lines.append) == 0
    assert "runs: 27" in lines


def real_env_file(tmp_path, password=True):
    pass_file = tmp_path / "pass"
    pass_file.write_text("secret\n", encoding="utf-8")
    data = env_data(tmp_path, brokers={"hub": {"user": "orchestrator", "password_file": str(pass_file)}, "cloud": {"user": "orchestrator", "password_file": str(pass_file)}})
    path = tmp_path / "env.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_campaign_is_refused_while_another_one_runs(tmp_path):
    rig = Rig(tmp_path)
    calls = []

    class Busy(Bed):
        def _answer(self, command):
            calls.append(command)
            if command.argv[0] == "cat":
                return Result(0, json.dumps({"phase": "measure", "run_id": "latency-fog-good-n10-i5-k00"}))
            return super()._answer(command)

    lines = []
    code = field_cli.main(
        [str(MATRICES / "field-f1.yml"), "--env", str(real_env_file(tmp_path)), "--data", str(tmp_path / "d"), "--yes"],
        out=lines.append,
        executor_factory=lambda env: Busy(rig.brokers),
        capture_factory=lambda env: None,
    )
    assert code == 2
    assert any("another campaign runs" in line for line in lines)
    assert calls[0].vm == "monitoring"


@pytest.mark.parametrize("channel", ["mqtt", "flash"])
def test_cli_full_run_writes_campaign_file(tmp_path, channel):
    rig = Rig(tmp_path)
    rig.flash_arch, rig.flash_tls = None, None

    class Quiet(Bed):
        def _answer(self, command):
            if command.argv[0] == "cat" and "current.json" in command.argv[1]:
                return Result(1, "", "cat: No such file or directory")
            return super()._answer(command)

    bed = Quiet(rig.brokers)
    bed.emit_rule = False
    data = tmp_path / "d"

    def prompt(text):
        return ""

    code = field_cli.main(
        [str(MATRICES / "field-f1.yml"), "--env", str(real_env_file(tmp_path)), "--data", str(data), "--yes", "--limit", "1", "--config-channel", channel],
        out=lambda line: None,
        prompt=prompt,
        executor_factory=lambda env: bed,
        capture_factory=lambda env: BrokerCapture(env, client_factory=rig.client_factory, clock=bed.clock.now, connect_wait_s=0, log=lambda line: None),
        clock=bed.clock,
    )
    campaign = json.loads((data / "field-f1" / "campaign.json").read_text(encoding="utf-8"))
    assert campaign["target"] == "field" and len(campaign["plan"]) == 27
    state = json.loads((data / "field-f1" / "state.json").read_text(encoding="utf-8"))
    if channel == "flash":
        assert code == 1
        assert state["firmware"]["arch"] in ("edge", "fog", "cloud")
    else:
        assert code == 0
        assert "firmware" not in state
        [meta_path] = (data / "field-f1").glob("*/meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["status"] == "ok" and meta["config"]["channel"] == "mqtt" and meta["config_check"]["status"] == "pass"
    assert not list((data / "field-f1").glob("*/mqtt_hub.jsonl"))


def constants_of(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and isinstance(node.value, (ast.List, ast.Dict, ast.Tuple))
        and all(isinstance(child, (ast.List, ast.Dict, ast.Tuple, ast.Constant)) for child in ast.iter_child_nodes(node.value) if not isinstance(child, (ast.Load, ast.Store)))
    }


ANALYSIS_FORMAT = constants_of(REPO / "analysis" / "make_fake_data.py")
FILE_COLUMNS = {
    "readings.csv": "FIELD_READING_COLUMNS",
    "power.csv": "POWER_COLUMNS",
    "traffic.csv": "TRAFFIC_COLUMNS",
    "fault.csv": "FAULT_COLUMNS",
    "actuator.csv": "ACTUATOR_COLUMNS",
    "events.csv": "EVENT_COLUMNS",
    "results.csv": "RESULT_COLUMNS",
}


def field_matrix(name, **factors):
    chosen = {"arch": ["fog"], "tls": [False], **factors}
    return build_field_matrix(
        {
            "name": name, "target": "field", "seed": 3,
            "defaults": {"timing": {"warmup_s": 30, "measure_s": 300, "outage_at_s": 60, "recovery_s": 120, "drain_s": 10, "cooldown_s": 5, "overhead_s": 10}},
            "experiments": [{"name": "unit", "factors": chosen}],
        }
    )


def header(path):
    return path.read_text(encoding="utf-8").splitlines()[0].split(",")


@pytest.mark.parametrize("name", sorted(FILE_COLUMNS))
def test_column_constants_are_the_analysis_ones(tmp_path, name):
    matrix = field_matrix("field-f2", fault=["node"], fault_s=[60]) if name in ("fault.csv", "actuator.csv", "events.csv") else field_matrix("field-f1")
    rig = Rig(tmp_path)
    _, run_dir, _ = rig.run_single(matrix)
    assert header(run_dir / name) == ANALYSIS_FORMAT[FILE_COLUMNS[name]]


def test_module_columns_match_the_analysis_generator():
    assert READING_COLUMNS == ANALYSIS_FORMAT["FIELD_READING_COLUMNS"]
    assert POWER_COLUMNS == ANALYSIS_FORMAT["POWER_COLUMNS"]
    assert TRAFFIC_COLUMNS == ANALYSIS_FORMAT["TRAFFIC_COLUMNS"]
    assert FAULT_COLUMNS == ANALYSIS_FORMAT["FAULT_COLUMNS"]
    assert ACTUATOR_COLUMNS == ANALYSIS_FORMAT["ACTUATOR_COLUMNS"]
    assert EVENT_COLUMNS == ANALYSIS_FORMAT["EVENT_COLUMNS"]


def test_reading_intervals_match_the_firmware():
    text = (REPO / "firmware" / "lib" / "agri_core" / "src" / "node_config.h").read_text(encoding="utf-8")
    assert f"FIELD_READING_INTERVAL_MS = {int(READING_INTERVAL_S['n1'] * 1000)};" in text
    assert f"CLIMATE_READING_INTERVAL_MS = {int(READING_INTERVAL_S['n2'] * 1000)};" in text
    assert str(int(EDGE_SUMMARY_S * 1000)) in text or str(int(EDGE_SUMMARY_S * 1000000)) in (REPO / "firmware" / "lib" / "agri_core" / "src" / "node_core.cpp").read_text(encoding="utf-8") + text


def test_meta_has_what_the_analysis_loader_needs(tmp_path):
    rig = Rig(tmp_path)
    _, _, meta = rig.run_single(field_matrix("field-f1", tls=[True]))
    assert meta["matrix"]["name"] == "field-f1"
    assert meta["condition"]["tls"] is True and meta["condition"]["rep"] == 0
    assert set(meta["window"]) == {"start", "end", "seconds"}
    rig = Rig(tmp_path / "second")
    _, _, meta = rig.run_single(field_matrix("field-f2", fault=["hub"], fault_s=[60]))
    assert meta["matrix"]["name"] == "field-f2"
    assert meta["condition"]["fault"] == "hub" and meta["condition"]["fault_s"] == 60


def write_raw(run_dir, records):
    with (run_dir / "mqtt_hub.jsonl").open("w", encoding="utf-8") as stream:
        for rx_ts, topic, message in records:
            stream.write(json.dumps({"rx_ts": rx_ts, "topic": topic, "payload": json.dumps(message)}) + "\n")


def reading(device, seq, ts, arch="fog"):
    return ("agri/sensors/" + device, {"device_id": device, "arch": arch, "ts": ts, "soil_moisture": 40.0, "temp_c": 20.0, "humidity": 50.0, "source": "esp32", "msg_id": f"{device}.1.{int(ts)}.{seq}"})


def test_expected_readings_use_the_cadence_and_the_sequence(tmp_path):
    records = [(START + seq, *reading("n2", seq, START + seq)) for seq in (1, 2, 5)]
    write_raw(tmp_path, records)
    messages = read_field_messages(tmp_path, "r", "fog", ("hub",))
    assert expected_readings(messages, "fog", START, START + 20) == {"n1": 4, "n2": 5}
    assert expected_readings(messages, "edge", START, START + 600)["n1"] == 10


def test_power_ids_are_not_counted_as_expected_readings(tmp_path):
    power = {"device_id": "n1", "ts": START + 2, "arch": "fog", "tls": False, "current_ma": 1.0, "voltage_v": 5.0, "power_mw": 5.0, "msg_id": f"n1.1.{int(START)}.2.p"}
    records = [(START + 1, *reading("n1", 1, START + 1)), (START + 2, "agri/power/n1", power), (START + 3, *reading("n1", 3, START + 3))]
    write_raw(tmp_path, records)
    messages = read_field_messages(tmp_path, "r", "fog", ("hub",))
    assert expected_readings(messages, "fog", START, START + 4)["n1"] == 2


def status(node, ts, **extra):
    return ("agri/status/" + node, {"node": node, "ts": ts, "wan_state": extra.pop("wan_state", "up"), "queue_len": 0, **extra})


def test_wan_events_come_from_fieldfog(tmp_path):
    write_raw(tmp_path, [(START, *status("fieldfog", START, wan_state="down")), (START + 60, *status("fieldfog", START + 60))])
    events = fault_events("r", read_field_messages(tmp_path, "r", "fog", ("hub",)), "wan", START, START + 60)
    assert [(e["node"], e["event"]) for e in events] == [("fieldfog", "wan_down"), ("fieldfog", "wan_up")]


def test_hub_events_come_from_the_link_stop_and_the_first_heartbeat(tmp_path):
    stop = {"device_id": "n1", "arch": "fog", "ts": START + 12, "action": "close", "reason": "threshold", "decision_ms": 0.0, "msg_id": f"n1.1.{int(START)}.9.link_lost"}
    write_raw(tmp_path, [(START + 70, "agri/actuator/n1", stop), (START + 75, *status("n1", START + 74, uptime_s=1.0)), (START + 85, *status("n1", START + 84, uptime_s=2.0))])
    events = fault_events("r", read_field_messages(tmp_path, "r", "fog", ("hub",)), "hub", START, START + 60)
    assert [(e["event"], e["ts"]) for e in events] == [("link_lost", START + 12), ("link_back", START + 75)]


def test_hub_without_a_link_stop_has_no_invented_detection(tmp_path):
    write_raw(tmp_path, [(START + 75, *status("n1", START + 74, uptime_s=1.0))])
    events = fault_events("r", read_field_messages(tmp_path, "r", "edge", ("hub",)), "hub", START, START + 60)
    assert [event["event"] for event in events] == ["link_back"]


def analysis_python():
    folder = REPO / "analysis" / ".venv"
    for candidate in (folder / "Scripts" / "python.exe", folder / "bin" / "python"):
        if candidate.exists():
            return candidate
    return None


@pytest.mark.skipif(analysis_python() is None, reason="analysis/.venv is missing, run tools/run_tests.py analysis to run this end-to-end check")
def test_collected_runs_go_through_the_real_analysis(tmp_path):
    data = tmp_path / "data"
    for name, factors in (("field-f1", {"arch": ["fog", "edge"], "tls": [False, True]}), ("field-f2", {"arch": ["fog"], "fault": ["node", "wan", "hub"], "fault_s": [60]})):
        matrix = field_matrix(name, **factors)
        for condition in matrix.conditions:
            rig = Rig(tmp_path / f"rig-{condition.run_id}")
            rig.campaign_dir = data / name
            rig.flash_arch, rig.flash_tls = condition.arch, condition.tls
            assert rig.orchestrator(matrix).run_one(condition, 1) == "ok"
    out = tmp_path / "out"
    result = subprocess.run([str(analysis_python()), "-m", "analysis.run", str(data), "--out", str(out)], cwd=REPO, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    f1 = rows(next(out.rglob("field_f1_runs.csv")))
    assert len(f1) == 4
    assert all(float(row["n1_mwh_per_h"]) > 0 for row in f1)
    assert all(float(row["field_exit_mb_per_h"]) > 0 and float(row["mgmt_mb_per_h"]) > 0 for row in f1)
    f2 = {row["fault"]: row for row in rows(next(out.rglob("field_f2_runs.csv")))}
    assert set(f2) == {"node", "wan", "hub"}
    assert float(f2["node"]["detection_s"]) >= 0
    assert f2["node"]["lost_readings"] != ""


def test_virtual_collection_ignores_the_hub_series():
    assert all('vm!="hub"' in query for query in prom.VM_QUERIES.values())
    seen = []

    class Recorder(prom.Prometheus):
        def query(self, query, at):
            seen.append(query)
            return []

    prom.collect_service_metrics(Recorder("http://x"), "r", {"final": 1.0})
    assert seen and all('vm!="hub"' in query for query in seen)


def test_virtual_placement_table_is_untouched_by_field_rows():
    from agri_exp.collect import load_placement
    from agri_exp.envconfig import PLACEMENT_TABLE

    assert not [key for key in load_placement(PLACEMENT_TABLE) if key[1] == "hub"]


def test_monitor_role_on_the_hub_reads_every_captured_topic():
    allowed = (REPO / "broker" / "roles" / "hub" / "monitor.acl").read_text(encoding="utf-8").splitlines()
    assert {f"topic read {topic}" for topic in FIELD_TOPICS} <= {line.strip() for line in allowed}



def test_mqtt_channel_publishes_mode_tls_and_the_stimulus_to_both_nodes(rig):
    status, run_dir, meta = rig.run_single(matrix_of(tls=[True]))
    assert status == "ok", meta
    commands = [command.argv for command in rig.bed.log if "node-config.sh" in command.shell()]
    assert [argv[2] for argv in commands] == ["n1", "n2"]
    n1, n2 = commands
    assert n1[:9] == ("bash", "field/node-config.sh", "n1", "--arch", "fog", "--tls", "on", "--run-id", meta["run_id"])
    config = meta["config"]
    stimulus = config["stimulus"]
    assert n1[9:] == ("--stimulus", f"{stimulus['epoch']}:140:70:20:60")
    assert "--stimulus" not in n2
    assert (stimulus["period_s"], stimulus["dry_s"], stimulus["dry_pct"], stimulus["wet_pct"]) == (140, 70, 20, 60)
    assert stimulus["epoch"] == config["window_plan"] == meta["window"]["start"]
    assert config["slip_s"] == 0
    assert set(config["cfg"]) == {"n1", "n2"} and all(len(value) == 12 for value in config["cfg"].values())
    assert config["published_at"] < meta["phases"]["warmup"]
    assert meta["config_check"]["status"] == "pass"
    assert meta["config_check"]["stimulus_readings"] > 0
    assert rig.prompts == []
    readings = rows(run_dir / "readings.csv")
    n1_rows = [row for row in readings if row["device_id"] == "n1"]
    assert n1_rows and all(row["stimulus"] == "true" and row["probe_moisture"] == "41.5" and row["probe_raw"] == "2453" and row["probe_raw_30"] == "2400" for row in n1_rows)
    assert all(row["stimulus"] == "" and row["probe_raw"] == "" for row in readings if row["device_id"] == "n2")


def test_mqtt_channel_never_asks_for_a_reflash(rig):
    matrix = build_field_matrix(
        {
            "name": "u", "target": "field", "seed": 1, "randomize": False,
            "defaults": {"timing": {"warmup_s": 30, "measure_s": 20, "drain_s": 1, "cooldown_s": 1}},
            "experiments": [{"name": "a", "factors": {"arch": ["fog", "edge", "cloud"], "tls": [False, True]}}],
        }
    )
    orchestrator = rig.orchestrator(matrix)
    statuses = [orchestrator.run_one(condition, number) for number, condition in enumerate(matrix.plan(), 1)]
    assert statuses == ["ok"] * 6
    assert rig.prompts == []
    assert [(config["--arch"], config["--tls"]) for config in rig.bed.configs if config["device"] == "n1"] == [(c.arch, "on" if c.tls else "off") for c in matrix.plan()]


@pytest.mark.parametrize("fault", ["wan", "hub", "node"])
def test_f2_fault_starts_fifteen_seconds_into_a_dry_half(rig, fault):
    status, _, meta = rig.run_single(matrix_of(fault=[fault], fault_s=[60]))
    assert status == "ok", meta
    config = meta["config"]
    assert config["fault_phase_s"] == 15
    assert config["fault_phase_s"] < config["stimulus"]["dry_s"]
    assert meta["fault"]["down_ts"] == config["stimulus"]["epoch"] + 15


def test_another_cfg_inside_the_window_makes_the_run_invalid(rig):
    original = rig.bed.tick
    ticks = []

    def tick():
        ticks.append(1)
        if len(ticks) == 9:
            rig.bed.cfg["n1"] = "ffffffffffff"
        original()

    rig.bed.tick = tick
    status, _, meta = rig.run_single(matrix_of())
    assert status == "invalid"
    assert "configuration not as planned" in meta["error"]
    assert "n1 heartbeats carry cfg ['ffffffffffff']" in meta["config_check"]["detail"]


def test_failed_publish_fails_the_run(rig):
    rig.bed.fail_on = {"node-config.sh n1": Result(1, "", "error: field/config/n1 not published")}
    status, _, meta = rig.run_single(matrix_of())
    assert status == "failed"
    assert "configure n1 failed with exit 1" in meta["error"]


def test_operator_last_puts_the_n2_power_runs_at_the_end_and_splits_the_days(tmp_path):
    matrix = load_field_matrix(MATRICES / "field-f2.yml")
    lines = []
    assert field_cli.main([str(MATRICES / "field-f2.yml"), "--list", "--operator-last"], out=lines.append) == 0
    listed = [line.split()[1] for line in lines if line.strip()[:1].isdigit() and "seed" in line]
    faults = [matrix.by_run_id()[run_id].fault for run_id in listed]
    assert len(listed) == 36
    assert faults[:27] == [fault for fault in faults[:27] if fault != "node"] and set(faults[27:]) == {"node"}
    plan_order = [condition.run_id for condition in matrix.plan()]
    assert listed[:27] == [run_id for run_id in plan_order if matrix.by_run_id()[run_id].fault != "node"]
    day_two = []
    assert field_cli.main([str(MATRICES / "field-f2.yml"), "--dry-run", "--operator-last", "--limit", "27", "--detail", "all", "--data", str(tmp_path), "--env", str(EXPERIMENTS / "env-field.example.yml")], out=day_two.append) == 0
    text = "\n".join(day_two)
    assert "[operator]" not in text
    assert "fault.sh node" not in text
    assert sum(1 for line in day_two if "field/fault.sh" in line and "pkill" not in line) == 27
    day_three = []
    assert field_cli.main([str(MATRICES / "field-f2.yml"), "--dry-run", "--operator-last", "--only", *listed[27:], "--detail", "all", "--data", str(tmp_path), "--env", str(EXPERIMENTS / "env-field.example.yml")], out=day_three.append) == 0
    prompts = [line for line in day_three if "[operator]" in line]
    assert len(prompts) == 18
    assert sum(1 for line in prompts if "Cut the power of N2" in line) == 9
    assert all("N2" in line for line in prompts)
    assert sum(condition.estimate_s() for condition in matrix.conditions if condition.fault != "node") == 18 * 1100 + 9 * 1580
    assert sum(condition.estimate_s() for condition in matrix.conditions if condition.fault == "node") == 9 * 1100


def test_flash_channel_dry_run_still_prints_the_reflash_prompt(tmp_path):
    lines = []
    code = field_cli.main([str(MATRICES / "field-f1.yml"), "--dry-run", "--config-channel", "flash", "--data", str(tmp_path), "--env", str(EXPERIMENTS / "env-field.example.yml")], out=lines.append)
    assert code == 0
    assert any("[operator] Reflash both nodes" in line for line in lines)
    assert not any("node-config.sh" in line for line in lines)
    mqtt = []
    assert field_cli.main([str(MATRICES / "field-f1.yml"), "--dry-run", "--data", str(tmp_path), "--env", str(EXPERIMENTS / "env-field.example.yml")], out=mqtt.append) == 0
    assert not any("[operator]" in line for line in mqtt)
    assert sum(1 for line in mqtt if "field/node-config.sh" in line) == 2
