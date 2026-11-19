import json

import pytest
from conftest import CLOUD, sensor
from prometheus_client import generate_latest

from agri_common import sync

FORWARDER = {"UPSTREAM_SYNC": "on", "SYNC_FORWARD": "on", "UPSTREAM_MQTT_HOST": CLOUD}


def event(device="vs-edge1-0001", number=1):
    return {
        "kind": "event", "event": "result", "sync_id": f"result.run.{device}.{number}", "msg_id": f"run.{device}.{number}",
        "device_id": device, "arch": "fog", "node": "fog", "action": "open", "profile": "rural", "devices": 10,
        "t_sensor": 1_760_000_000.0, "t_decision": 1_760_000_000.1, "t_actuator": 1_760_000_000.3,
    }


def summary(device="vs-edge1-0001", start=1_760_000_040.0):
    return {
        "kind": "summary", "sync_id": sync.summary_id("fog", device, start), "device_id": device, "arch": "fog", "node": "fog",
        "window_start": start, "window_end": start + 60, "count": 1, "anomalies": 0,
        "fields": {"soil_moisture": {"count": 1, "min": 40.0, "mean": 40.0, "max": 40.0}}, "actuator_state": None,
    }


def publish(harness, message):
    harness.fog.inject(sync.topic(message["kind"], message["device_id"]), sync.encode(message), sender="decision-fog")


def cloud_sync(harness):
    return [json.loads(message.payload) for message in harness.cloud.messages("sync/#")]


def test_off_by_default_forwards_nothing_and_has_no_sync_metrics(make_harness):
    harness = make_harness(SYNC_FORWARD="on", UPSTREAM_MQTT_HOST=CLOUD)
    assert not harness.config.forwards_sync and harness.gateway.sync is None
    publish(harness, event())
    assert harness.cloud.messages() == []
    assert "sync_" not in generate_latest(harness.gateway.metrics.registry).decode()


@pytest.mark.parametrize("env", [
    {"PLACEMENT": "cloud", **FORWARDER},
    {"PLACEMENT": "edge", "EDGE_ID": "edge1", "UPSTREAM_SYNC": "on", "UPSTREAM_MQTT_HOST": CLOUD},
    {"PLACEMENT": "fog", "UPSTREAM_SYNC": "on", "UPSTREAM_MQTT_HOST": CLOUD},
])
def test_only_the_fog_forwarder_in_edge_and_fog_forwards(make_harness, env):
    harness = make_harness(**env)
    assert harness.gateway.sync is None
    publish(harness, event())
    assert cloud_sync(harness) == []


def test_fog_placement_routes_and_forwards_sync_unchanged(make_harness):
    harness = make_harness(PLACEMENT="fog", **FORWARDER)
    assert harness.config.routes and harness.config.forwards_sync
    harness.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor())
    publish(harness, event())
    publish(harness, summary())
    assert len(harness.fog.messages("agri/sensors/+")) == 1
    forwarded = harness.cloud.messages("sync/#")
    assert [message.topic for message in forwarded] == ["sync/event/vs-edge1-0001", "sync/summary/vs-edge1-0001"]
    assert [json.loads(message.payload) for message in forwarded] == [event(), summary()]
    assert harness.cloud.messages("agri/#") == []
    assert harness.metric("sync_forwarded_messages_total", kind="event", outcome="sent") == 1
    assert harness.metric("sync_info", role="forwarder", upstream_sync="on", summary_s="-") == 1


def test_edge_placement_fog_gateway_only_forwards(make_harness):
    harness = make_harness(PLACEMENT="edge", **FORWARDER)
    assert harness.config.role == "sync_forward" and not harness.config.routes
    harness.send("raw/agri/edge1/sensors/vs-edge1-0001", sensor(arch="edge"))
    harness.fog.inject("agri/cmd/vs-edge1-0001", {"action": "open", "ts": 1_760_000_000.0, "msg_id": "m1"})
    publish(harness, event())
    assert harness.fog.messages("agri/sensors/+") == []
    assert harness.fog.messages("raw/agri/edge1/cmd/+") == []
    assert len(cloud_sync(harness)) == 1


def test_duplicates_and_invalid_messages_are_not_forwarded(make_harness):
    harness = make_harness(PLACEMENT="fog", **FORWARDER)
    publish(harness, event())
    publish(harness, event())
    harness.fog.inject("sync/event/vs-edge1-0001", b"not json", sender="decision-fog")
    harness.fog.inject("sync/event/vs-edge1-0002", sync.encode(event()), sender="decision-fog")
    harness.fog.inject("sync/summary/vs-edge1-0001", sync.encode(event()), sender="decision-fog")
    assert len(cloud_sync(harness)) == 1
    assert harness.metric("sync_deduplicated_messages_total", kind="event") == 1
    assert harness.metric("sync_invalid_messages_total", reason="bad_json") == 1
    assert harness.metric("sync_invalid_messages_total", reason="id_mismatch") == 2


def test_outage_with_store_and_forward_buffers_and_drains_in_order(make_harness):
    harness = make_harness(PLACEMENT="fog", GATEWAY_PUBLISHER="auto", **FORWARDER)
    publish(harness, event(number=0))
    harness.sync_upstream.drop()
    for number in range(1, 21):
        harness.clock.advance(1)
        publish(harness, event(number=number))
        harness.gateway.tick()
    assert len(cloud_sync(harness)) == 1
    assert harness.metric("sync_queue_length") == 20
    assert harness.metric("sync_forwarded_messages_total", kind="event", outcome="queued") == 20
    harness.sync_upstream.reconnect()
    for _ in range(20):
        harness.clock.advance(0.1)
        harness.gateway.tick()
    numbers = [int(message["sync_id"].rsplit(".", 1)[1]) for message in cloud_sync(harness)]
    assert numbers == list(range(21))
    assert harness.metric("sync_queue_length") == 0
    assert harness.metric("sync_drained_messages_total") == 20
    assert harness.metric("sync_drains_total") == 1
    assert 0 < harness.metric("sync_drain_seconds") <= 2
    assert harness.metric("sync_lost_messages_total") == 0
    assert harness.metric("sf_queue_length") == 0


def test_outage_without_store_and_forward_drops_and_counts(make_harness):
    harness = make_harness(PLACEMENT="fog", GATEWAY_PUBLISHER="direct", **FORWARDER)
    assert harness.config.sync_sf.enabled is False
    publish(harness, event(number=0))
    harness.sync_upstream.drop()
    for number in range(1, 6):
        publish(harness, event(number=number))
    harness.sync_upstream.reconnect()
    publish(harness, event(number=6))
    harness.gateway.tick()
    numbers = [int(message["sync_id"].rsplit(".", 1)[1]) for message in cloud_sync(harness)]
    assert numbers == [0, 6]
    assert harness.metric("sync_lost_messages_total") == 5
    assert harness.metric("sync_forwarded_messages_total", kind="event", outcome="lost") == 5
    assert harness.metric("sync_store_enabled") == 0


def test_sync_queue_has_its_own_database(make_harness, tmp_path):
    harness = make_harness(PLACEMENT="fog", **FORWARDER)
    assert harness.config.sync_sf.db_path == str(tmp_path / "sync-gateway.db")
    assert harness.config.sync_sf.db_path != harness.config.sf.db_path
    assert harness.config.sync_upstream.client_id == "gateway-fog-sync"
    assert harness.config.sync_upstream.tls is True
