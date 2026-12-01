import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest
from agri_common.config import MqttSettings
from agri_common.mqtt import MqttClient
from agri_common.testing import FakeBroker, client_factory

from app.config import load_settings
from app.db import Database
from app.ingest import IngestStats, Ingestor
from app.internal import BROKER_STATE_PATH, InternalServer
from app.mqtt_client import BrokerGate
from app.runstate import RunState

from .conftest import NOW, Clock, sensor


def write_current(directory, **values):
    body = {"phase": "measure", "run_id": "latency-fog-rural-n10-i5-k01", "family": "latency",
            "condition": {"arch": "fog", "profile": "rural", "devices": 10, "outage_s": 0, "store_forward": True},
            "round": 1, "phase_started_at": NOW - 10, "phase_ends_at": NOW + 50, "done": 3, "total": 10, "eta_s": 600,
            "placement": "fog", "profile": "rural", "wan_state": "up", "updated_at": NOW}
    body.update(values)
    (directory / "current.json").write_text(json.dumps(body), encoding="utf-8")


@pytest.fixture
def state_dir(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    return folder


@pytest.fixture
def run_state(state_dir):
    return RunState(state_dir, 30)


def test_missing_file_means_idle(run_state):
    current = run_state.current(NOW)
    assert current["phase"] == "idle" and current["active"] is False and current["stale"] is False


def test_all_interface_keys_are_read(run_state, state_dir):
    write_current(state_dir)
    current = run_state.current(NOW)
    assert current["phase"] == "measure" and current["active"] is True and current["stale"] is False
    assert current["run_id"] == "latency-fog-rural-n10-i5-k01" and current["family"] == "latency"
    assert current["condition"] == {"arch": "fog", "profile": "rural", "devices": 10, "outage_s": 0, "store_forward": True}
    assert current["phase_remaining_s"] == 50
    assert (current["done"], current["total"], current["eta_s"], current["round"]) == (3, 10, 600, 1)
    assert (current["placement"], current["profile"], current["wan_state"]) == ("fog", "rural", "up")


def test_idle_phase_in_the_file(run_state, state_dir):
    write_current(state_dir, phase="idle", updated_at=NOW - 9999)
    current = run_state.current(NOW)
    assert current["active"] is False and current["stale"] is False


def test_old_update_while_running_is_stale(run_state, state_dir):
    write_current(state_dir, phase="warmup", phase_ends_at=None, updated_at=NOW - 31)
    current = run_state.current(NOW)
    assert current["stale"] is True and current["active"] is True


def test_long_measure_phase_written_once_is_not_stale(run_state, state_dir):
    write_current(state_dir, phase="measure", phase_started_at=NOW - 60, phase_ends_at=NOW + 840, updated_at=NOW - 60)
    current = run_state.current(NOW)
    assert current["active"] is True and current["stale"] is False


def test_long_measure_phase_is_stale_once_its_end_is_overdue(run_state, state_dir):
    write_current(state_dir, phase="measure", phase_started_at=NOW - 931, phase_ends_at=NOW - 31, updated_at=NOW - 931)
    assert run_state.current(NOW)["stale"] is True


def test_missing_updated_at_is_stale(run_state, state_dir):
    write_current(state_dir, updated_at=None)
    assert run_state.current(NOW)["stale"] is True


@pytest.mark.parametrize("raw", ["{not json", "[1]", '{"phase": 3}', '{"phase": ""}', "{}"])
def test_unreadable_file_counts_as_active(run_state, state_dir, raw):
    (state_dir / "current.json").write_text(raw, encoding="utf-8")
    current = run_state.current(NOW)
    assert current["phase"] == "unknown" and current["active"] is True and current["problem"] == "state_unreadable"


def test_missing_folder_counts_as_active(tmp_path):
    current = RunState(tmp_path / "absent", 30).current(NOW)
    assert current["phase"] == "unknown" and current["problem"] == "state_folder_missing"


def test_live_file(run_state, state_dir):
    assert run_state.live()["windows"] == []
    windows = [{"t": NOW - 10, "n_results": 5, "n_expected": 6, "p50_ms": None, "p95_ms": 9.5, "queue_len": 0, "decision_cpu": None},
               {"t": "bad"}, "junk"]
    (state_dir / "live.json").write_text(json.dumps({"run_id": "r", "windows": windows}), encoding="utf-8")
    live = run_state.live()
    assert live["run_id"] == "r" and len(live["windows"]) == 1
    assert live["windows"][0]["p50_ms"] is None and live["windows"][0]["p95_ms"] == 9.5


def test_live_file_broken_gives_nothing(run_state, state_dir):
    (state_dir / "live.json").write_text("{oops", encoding="utf-8")
    assert run_state.live()["windows"] == []


def test_outage_intervals_are_tracked_per_run(run_state, state_dir):
    write_current(state_dir)
    run_state.track_outage(run_state.current(NOW), NOW)
    assert run_state.outages == []
    write_current(state_dir, phase="outage", phase_started_at=NOW + 5, wan_state="down", updated_at=NOW + 10)
    run_state.track_outage(run_state.current(NOW + 10), NOW + 10)
    assert run_state.outages == [{"start": NOW + 5, "end": None}]
    write_current(state_dir, phase="recovery", wan_state="up", updated_at=NOW + 70)
    run_state.track_outage(run_state.current(NOW + 70), NOW + 70)
    assert run_state.outages == [{"start": NOW + 5, "end": NOW + 70}]
    write_current(state_dir, run_id="next", updated_at=NOW + 80)
    run_state.track_outage(run_state.current(NOW + 80), NOW + 80)
    assert run_state.outages == []


@pytest.fixture
def gate_world(tmp_path, state_dir):
    brokers = {"fog-host": FakeBroker("fog"), "cloud-host": FakeBroker("cloud"), "hub-host": FakeBroker("hub")}
    env = {"SESSION_SECRET": "x" * 40}
    for prefix, host in (("FOG", "fog-host"), ("CLOUD", "cloud-host"), ("HUB", "hub-host")):
        env.update({f"{prefix}_MQTT_HOST": host, f"{prefix}_MQTT_USER": "monitor", f"{prefix}_MQTT_PASSWORD": "pw"})
    env["CLOUD_MQTT_TLS"] = "off"
    settings = load_settings(env)
    db = Database(tmp_path / "t.db")
    ingestor = Ingestor(db, IngestStats(), 300, clock=Clock())
    gate = BrokerGate(settings, ingestor, RunState(state_dir, 30), client_factory(brokers), clock=Clock())
    return gate, brokers, state_dir, db


def test_gate_starts_closed_before_the_first_poll(gate_world):
    gate, brokers, _, _ = gate_world
    assert gate.state() == {"connected": False, "brokers": {"fog": False, "cloud": False, "hub": False}}
    assert all(not b.sessions for b in brokers.values())


def test_gate_opens_all_brokers_on_idle(gate_world):
    gate, brokers, _, _ = gate_world
    gate.poll()
    assert gate.state() == {"connected": True, "brokers": {"fog": True, "cloud": True, "hub": True}}
    assert brokers["hub-host"].sessions["monitor-hub"].connected


def test_gate_closes_on_run_and_reopens_only_on_idle(gate_world):
    gate, brokers, state_dir, db = gate_world
    gate.poll()
    clients = {name: b.sessions[f"monitor-{name.split('-')[0]}"] for name, b in brokers.items()}
    write_current(state_dir)
    gate.poll()
    assert gate.state()["connected"] is False
    assert all(not client.connected for client in clients.values())
    assert gate.allowed is False
    brokers["fog-host"].inject("agri/sensors/d", json.dumps(sensor(device="d")))
    assert db.query("SELECT COUNT(*) AS c FROM sensor_readings")[0]["c"] == 0

    gate.poll()
    assert gate.state()["connected"] is False

    write_current(state_dir, phase="idle")
    gate.poll()
    assert gate.state()["connected"] is True
    brokers["fog-host"].inject("agri/sensors/d", json.dumps(sensor(device="d")))
    assert db.query("SELECT COUNT(*) AS c FROM sensor_readings")[0]["c"] == 1


@pytest.mark.parametrize("change", [
    lambda folder: write_current(folder, updated_at=NOW - 9999),
    lambda folder: (folder / "current.json").write_text("{broken", encoding="utf-8"),
])
def test_stale_or_broken_state_keeps_connections_closed(gate_world, change):
    gate, _, state_dir, _ = gate_world
    change(state_dir)
    gate.poll()
    assert gate.state()["connected"] is False
    gate.poll()
    assert gate.state()["connected"] is False


def test_hub_stays_off_when_not_configured(tmp_path, state_dir):
    brokers = {"fog-host": FakeBroker("fog")}
    settings = load_settings({"SESSION_SECRET": "x" * 40, "FOG_MQTT_HOST": "fog-host", "FOG_MQTT_USER": "u", "FOG_MQTT_PASSWORD": "p"})
    assert settings.hub is None
    ingestor = Ingestor(Database(tmp_path / "t.db"), IngestStats(), 300, clock=Clock())
    gate = BrokerGate(settings, ingestor, RunState(state_dir, 30), client_factory(brokers), clock=Clock())
    gate.poll()
    assert gate.state()["brokers"] == {"fog": True, "cloud": False, "hub": False}


def test_state_reports_a_client_that_did_not_close(gate_world):
    gate, brokers, state_dir, _ = gate_world
    gate.poll()
    client = brokers["fog-host"].sessions["monitor-fog"]
    client.stop = lambda: None
    write_current(state_dir)
    gate.poll()
    assert gate.state() == {"connected": True, "brokers": {"fog": True, "cloud": False, "hub": False}}
    client.drop()
    assert gate.state()["connected"] is False


class TinyBroker:
    def __init__(self):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.connections = []
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            conn, _ = self.server.accept()
        except OSError:
            return
        self.connections.append(conn)
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                kind = data[0] >> 4
                if kind == 1:
                    conn.sendall(b"\x20\x02\x00\x00")
                elif kind == 8:
                    conn.sendall(b"\x90\x03" + data[2:4] + b"\x01")
                elif kind == 14:
                    break
        except OSError:
            pass
        self.closed.set()
        conn.close()

    def stop(self):
        self.server.close()


def wait_until(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_broker_state_follows_a_real_socket(tmp_path, state_dir):
    broker = TinyBroker()
    settings = load_settings({"SESSION_SECRET": "x" * 40, "FOG_MQTT_HOST": "127.0.0.1", "FOG_MQTT_PORT": str(broker.port),
                              "FOG_MQTT_USER": "u", "FOG_MQTT_PASSWORD": "p"})
    ingestor = Ingestor(Database(tmp_path / "t.db"), IngestStats(), 300)
    gate = BrokerGate(settings, ingestor, RunState(state_dir, 30), MqttClient)
    try:
        gate.poll()
        assert wait_until(lambda: gate.state()["brokers"]["fog"] and broker.connections)
        assert wait_until(lambda: ingestor.stats.snapshot()["brokers"]["fog"]["connected"])
        write_current(state_dir, updated_at=time.time())
        gate.poll()
        assert gate.state() == {"connected": False, "brokers": {"fog": False, "cloud": False, "hub": False}}
        assert broker.closed.wait(5), "the broker must see the socket close"
    finally:
        gate.close()
        broker.stop()


def test_a_connect_in_progress_counts_as_connected(tmp_path, state_dir):
    server = socket.create_server(("127.0.0.1", 0))
    settings = MqttSettings(host="127.0.0.1", port=server.getsockname()[1], client_id="monitor-fog", clean_session=True)
    client = MqttClient(settings)
    from app.mqtt_client import socket_open
    try:
        assert socket_open(client) is False
        client.start()
        assert wait_until(lambda: socket_open(client))
        assert client.is_connected() is False
    finally:
        client.client.loop_stop()
        client.client.disconnect()
        server.close()


@pytest.fixture
def internal():
    state = {"connected": True, "brokers": {"fog": True, "cloud": False, "hub": False}}
    server = InternalServer("127.0.0.1", 0, lambda: state)
    server.start()
    yield server, state
    server.stop()


def fetch(port, path, method="GET"):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_internal_listener_answers_without_login(internal):
    server, state = internal
    status, body = fetch(server.port, BROKER_STATE_PATH)
    assert status == 200 and json.loads(body) == state


@pytest.mark.parametrize("path", ["/", "/api/me", "/api/vms", "/login", "/api/internal/other", BROKER_STATE_PATH + "/x"])
def test_internal_listener_serves_nothing_else(internal, path):
    assert fetch(internal[0].port, path)[0] == 404


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_internal_listener_has_no_write_method(internal, method):
    assert fetch(internal[0].port, BROKER_STATE_PATH, method)[0] == 501


@pytest.mark.parametrize("phase,age,stale", [
    ("services", 600, False), ("services", 900, True),
    ("capture", 180, False), ("capture", 240, True),
    ("collect", 500, False), ("teardown", 700, True),
    ("versions", 100, False), ("unknown_phase", 31, True),
])
def test_phases_without_a_planned_end_have_their_own_limit(run_state, state_dir, phase, age, stale):
    write_current(state_dir, phase=phase, phase_started_at=NOW - age, phase_ends_at=None, updated_at=NOW - age)
    assert run_state.current(NOW)["stale"] is stale


RUN = "latency-fog-rural-n10-i5-k01"


def write_progress(directory, run_id=RUN, updated_at=None, raw=None):
    body = raw if raw is not None else json.dumps({"format": 1, "target": "field", "run_id": run_id, "updated_at": updated_at})
    (directory / "progress.json").write_text(body, encoding="utf-8")


@pytest.mark.parametrize("phase,current_age,beat_age,ends,stale", [
    ("reset", 300, 300, None, True),
    ("reset", 300, 5, None, False),
    ("firmware", 1800, 1800, None, True),
    ("measure", 30, 300, 600, True),
    ("measure", 30, 59, 600, False),
])
def test_the_progress_heartbeat_decides_when_it_belongs_to_the_run(state_dir, phase, current_age, beat_age, ends, stale):
    write_current(state_dir, phase=phase, run_id=RUN, phase_started_at=NOW - current_age, updated_at=NOW - current_age,
                  phase_ends_at=None if ends is None else NOW + ends)
    write_progress(state_dir, updated_at=NOW - beat_age)
    assert RunState(state_dir, 60).current(NOW)["stale"] is stale


def test_without_progress_the_phase_limits_decide(state_dir):
    write_current(state_dir, phase="reset", run_id=RUN, phase_started_at=NOW - 300, updated_at=NOW - 300, phase_ends_at=None)
    assert RunState(state_dir, 60).current(NOW)["stale"] is False
    write_current(state_dir, phase="reset", run_id=RUN, phase_started_at=NOW - 700, updated_at=NOW - 700, phase_ends_at=None)
    assert RunState(state_dir, 60).current(NOW)["stale"] is True


@pytest.mark.parametrize("beat_age", [5, 3000])
def test_progress_of_another_run_is_ignored(state_dir, beat_age):
    write_current(state_dir, phase="reset", run_id=RUN, phase_started_at=NOW - 300, updated_at=NOW - 300, phase_ends_at=None)
    write_progress(state_dir, run_id="other-run", updated_at=NOW - beat_age)
    assert RunState(state_dir, 60).current(NOW)["stale"] is False
    write_current(state_dir, phase="reset", run_id=RUN, phase_started_at=NOW - 700, updated_at=NOW - 700, phase_ends_at=None)
    assert RunState(state_dir, 60).current(NOW)["stale"] is True


@pytest.mark.parametrize("updated_at,message", [
    (NOW + 120, "in the future"),
    ("yesterday", "no valid updated_at"),
    (None, "no valid updated_at"),
    (float("nan"), "no valid updated_at"),
])
def test_a_future_or_broken_heartbeat_is_stale_with_a_warning(state_dir, caplog, updated_at, message):
    write_current(state_dir, phase="measure", run_id=RUN, updated_at=NOW, phase_ends_at=NOW + 600)
    if isinstance(updated_at, float) and updated_at != updated_at:
        write_progress(state_dir, raw='{"run_id": "%s", "updated_at": NaN}' % RUN)
    else:
        write_progress(state_dir, updated_at=updated_at)
    with caplog.at_level("WARNING", logger="agri.monitor.runstate"):
        assert RunState(state_dir, 60).current(NOW)["stale"] is True
    assert message in caplog.text


def test_a_slightly_early_heartbeat_is_not_stale(state_dir):
    write_current(state_dir, phase="measure", run_id=RUN, updated_at=NOW, phase_ends_at=NOW + 600)
    write_progress(state_dir, updated_at=NOW + 2)
    assert RunState(state_dir, 60).current(NOW)["stale"] is False


def test_unreadable_progress_falls_back_to_the_phase_limits(state_dir):
    write_current(state_dir, phase="reset", run_id=RUN, phase_started_at=NOW - 300, updated_at=NOW - 300, phase_ends_at=None)
    write_progress(state_dir, raw="{not json")
    assert RunState(state_dir, 60).current(NOW)["stale"] is False
