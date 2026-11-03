import json
import re
from pathlib import Path

import pytest
from agri_common.testing import FakeBroker, client_factory

from app.config import load_settings
from app.db import Database
from app.ingest import IngestStats, Ingestor
from app.mqtt_client import BrokerGate
from app.runstate import RunState

from .conftest import NOW, Clock

REPO = Path(__file__).resolve().parents[2]
FIELD_PHASES = ("versions", "firmware", "reset", "services", "capture", "warmup", "measure", "outage", "recovery", "drain", "capture_stop", "teardown", "collect")


def field_state(phase, **changes):
    body = {
        "phase": phase, "run_id": "f1-fog-tls1-k00", "family": "f1",
        "condition": {"arch": "fog", "profile": "clear", "devices": 1, "outage_s": 0, "store_forward": True},
        "round": 1, "phase_started_at": NOW - 10, "phase_ends_at": None, "done": 0, "total": 18, "eta_s": 100.0,
        "placement": "fog", "profile": "clear", "wan_state": "up", "updated_at": NOW,
    }
    body.update(changes)
    return body


@pytest.fixture
def world(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    brokers = {"10.30.0.2": FakeBroker("hub")}
    settings = load_settings({"SESSION_SECRET": "x" * 40, "HUB_MQTT_HOST": "10.30.0.2", "HUB_MQTT_PORT": "1883", "HUB_MQTT_USER": "monitor", "HUB_MQTT_PASSWORD": "pw", "HUB_MQTT_TLS": "off"})
    ingestor = Ingestor(Database(tmp_path / "t.db"), IngestStats(), 300, clock=Clock())
    gate = BrokerGate(settings, ingestor, RunState(state_dir, 30), client_factory(brokers), clock=Clock())
    return gate, brokers["10.30.0.2"], state_dir, settings


def test_settings_match_the_monitor_listener(world):
    _, _, _, settings = world
    assert (settings.hub.host, settings.hub.port, settings.hub.user, settings.hub.tls) == ("10.30.0.2", 1883, "monitor", False)
    assert settings.hub.client_id == "monitor-hub"
    assert settings.hub.clean_session is True


def test_hub_connection_is_open_only_while_idle(world):
    gate, broker, state_dir, _ = world
    gate.poll()
    assert gate.state()["brokers"]["hub"] is True
    (state_dir / "current.json").write_text(json.dumps(field_state("warmup")), encoding="utf-8")
    gate.poll()
    assert gate.state() == {"connected": False, "brokers": {"fog": False, "cloud": False, "hub": False}}
    assert not broker.sessions["monitor-hub"].connected
    (state_dir / "current.json").write_text(json.dumps(field_state("idle", run_id=None)), encoding="utf-8")
    gate.poll()
    assert gate.state()["brokers"]["hub"] is True


@pytest.mark.parametrize("phase", FIELD_PHASES)
def test_every_field_phase_keeps_the_hub_closed(world, phase):
    gate, _, state_dir, _ = world
    (state_dir / "current.json").write_text(json.dumps(field_state(phase)), encoding="utf-8")
    gate.poll()
    assert gate.state()["connected"] is False


def test_phase_list_is_the_orchestrator_one():
    text = (REPO / "experiments" / "agri_exp" / "field_orchestrator.py").read_text(encoding="utf-8")
    block = re.search(r"FIELD_PHASES = \((.*?)\n\)", text, re.S).group(1)
    assert tuple(re.findall(r'"([a-z_]+)"', block)) == FIELD_PHASES


def test_old_state_of_a_field_run_keeps_the_connection_closed(world):
    gate, _, state_dir, _ = world
    (state_dir / "current.json").write_text(json.dumps(field_state("measure", updated_at=NOW - 900)), encoding="utf-8")
    gate.poll()
    assert gate.state()["connected"] is False


def test_compose_gives_the_panel_the_hub_settings():
    compose = (REPO / "monitor" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "env_file: .env" in compose
    example = (REPO / "monitor" / ".env.example").read_text(encoding="utf-8")
    for key in ("HUB_MQTT_HOST=", "HUB_MQTT_PORT=1883", "HUB_MQTT_USER=monitor", "HUB_MQTT_PASSWORD=", "HUB_MQTT_TLS=off"):
        assert key in example
    assert "127.0.0.1:8081:8081" in compose
