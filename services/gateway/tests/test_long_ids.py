import json

import pytest
from conftest import CLOUD, sensor
from prometheus_client import generate_latest

from agri_common import sync
from agri_common.ids import reading_msg_id
from agri_common.schema import MSG_ID_PATTERN

LONGEST_SYNC_RUN_ID = "outage-edge-rural-n100-i5-o600-sf0-sy1-k02"
LIMIT_RUN_ID = "r" * 48
DEVICE = "vs-edge1-0500"
SEQ = 999_999
PLACEMENTS = {
    "edge": {"PLACEMENT": "edge", "EDGE_ID": "edge1"},
    "fog": {"PLACEMENT": "fog"},
}
FORWARDERS = {
    "edge": {"PLACEMENT": "edge", "UPSTREAM_SYNC": "on", "SYNC_FORWARD": "on", "UPSTREAM_MQTT_HOST": CLOUD},
    "fog": {"PLACEMENT": "fog", "UPSTREAM_SYNC": "on", "SYNC_FORWARD": "on", "UPSTREAM_MQTT_HOST": CLOUD},
}


def test_longest_sync_run_id_fits_every_derived_id():
    assert len(LONGEST_SYNC_RUN_ID) == 42
    for run_id in (LONGEST_SYNC_RUN_ID, LIMIT_RUN_ID):
        msg_id = reading_msg_id(run_id, DEVICE, SEQ)
        for event in sync.EVENT_TYPES:
            assert sync.event_id(event, msg_id) == f"{event}.{msg_id}"
            assert MSG_ID_PATTERN.fullmatch(sync.event_id(event, msg_id))


@pytest.mark.parametrize("run_id", [LONGEST_SYNC_RUN_ID, LIMIT_RUN_ID])
@pytest.mark.parametrize("placement", sorted(PLACEMENTS))
def test_reading_and_command_with_the_longest_run_id_pass_gateway_validation(make_harness, placement, run_id):
    harness = make_harness(**PLACEMENTS[placement])
    msg_id = reading_msg_id(run_id, DEVICE, SEQ)
    reading = sensor(device=DEVICE, msg_id=msg_id, arch=placement)
    harness.send(f"raw/agri/edge1/sensors/{DEVICE}", reading)
    routed = harness.fog.messages("agri/sensors/+")
    assert [message.topic for message in routed] == [f"agri/sensors/{DEVICE}"]
    assert json.loads(routed[0].payload) == reading
    command = {"action": "open", "ts": 1_760_000_000.0, "msg_id": msg_id}
    harness.fog.inject(f"agri/cmd/{DEVICE}", command)
    assert [message.json() for message in harness.fog.messages(f"raw/agri/edge1/cmd/{DEVICE}")] == [command]
    assert "gw_invalid_messages_total{" not in generate_latest(harness.gateway.metrics.registry).decode()


@pytest.mark.parametrize("run_id", [LONGEST_SYNC_RUN_ID, LIMIT_RUN_ID])
@pytest.mark.parametrize("placement", sorted(FORWARDERS))
def test_sync_event_with_the_longest_run_id_is_forwarded(make_harness, placement, run_id):
    harness = make_harness(**FORWARDERS[placement])
    msg_id = reading_msg_id(run_id, DEVICE, SEQ)
    anomaly = {"device_id": DEVICE, "arch": placement, "ts": 1_760_000_000.2, "score": -0.1, "is_anomaly": True, "msg_id": msg_id}
    message = sync.anomaly_event(placement, anomaly, 1_760_000_000.0)
    assert message["sync_id"] == f"anomaly.{msg_id}"
    harness.fog.inject(sync.topic("event", DEVICE), sync.encode(message), sender="decision")
    forwarded = harness.cloud.messages("sync/#")
    assert [json.loads(item.payload) for item in forwarded] == [message]
    assert harness.metric("sync_forwarded_messages_total", kind="event", outcome="sent") == 1

