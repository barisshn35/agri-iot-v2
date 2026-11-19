import json

import pytest
from prometheus_client import generate_latest

from agri_common import schema
from decision.anomaly import AnomalyResult

SYNC_ON = {"UPSTREAM_SYNC": "on", "SYNC_SUMMARY_S": "60"}


class FlagEveryOther:
    def __init__(self):
        self.calls = 0

    def score(self, device_id, soil, temp, humidity, soil_temp):
        self.calls += 1
        flagged = self.calls % 2 == 0
        return AnomalyResult(score=-0.5 if flagged else 0.2, is_anomaly=flagged, infer_s=0.001)


def sync_messages(harness, kind="+"):
    return [json.loads(message.payload) for message in harness.broker.messages(f"sync/{kind}/+")]


def drive(harness, readings=6):
    for index in range(readings):
        harness.reading(20.0 if index % 2 == 0 else 50.0, msg_id=f"run.d1.{index}")
        commands = harness.commands()
        if commands and len(harness.results()) < len(commands):
            harness.clock.advance(0.2)
            harness.confirm(commands[-1])
        harness.clock.advance(61)
        harness.service.tick()


def test_off_by_default_publishes_no_sync_and_registers_no_sync_metric(make_harness):
    harness = make_harness()
    harness.service.detector = FlagEveryOther()
    drive(harness)
    assert harness.results()
    assert harness.broker.messages("sync/#") == []
    assert {message.topic.split("/")[0] for message in harness.broker.messages()} == {"agri"}
    assert "sync_" not in generate_latest(harness.service.metrics.registry).decode()
    assert harness.config.sync.active is False


def test_cloud_placement_ignores_the_setting(make_harness):
    harness = make_harness(PLACEMENT="cloud", **SYNC_ON)
    drive(harness)
    assert harness.broker.messages("sync/#") == []
    assert "sync_" not in generate_latest(harness.service.metrics.registry).decode()


@pytest.mark.parametrize("placement", ["edge", "fog"])
def test_one_event_per_result_and_per_flagged_anomaly(make_harness, placement):
    env = {"PLACEMENT": placement, **SYNC_ON}
    if placement == "edge":
        env.update(EDGE_ID="edge1", DEVICE_FILTER="*")
    harness = make_harness(**env)
    harness.service.detector = FlagEveryOther()
    drive(harness, readings=8)
    results = harness.results()
    anomalies = [message for message in harness.broker.payloads("agri/anomaly/+") if message["is_anomaly"]]
    events = sync_messages(harness, "event")
    result_events = [event for event in events if event["event"] == "result"]
    anomaly_events = [event for event in events if event["event"] == "anomaly"]
    assert results and anomalies
    assert sorted(event["msg_id"] for event in result_events) == sorted(result["msg_id"] for result in results)
    assert sorted(event["msg_id"] for event in anomaly_events) == sorted(anomaly["msg_id"] for anomaly in anomalies)
    assert len(anomaly_events) == 4
    ids = [event["sync_id"] for event in events]
    assert len(ids) == len(set(ids))
    for event in result_events:
        result = next(item for item in results if item["msg_id"] == event["msg_id"])
        assert {key: event[key] for key in ("t_sensor", "t_decision", "t_actuator", "profile", "devices", "arch")} == {
            key: result[key] for key in ("t_sensor", "t_decision", "t_actuator", "profile", "devices", "arch")
        }
        assert event["device_id"] == "d1" and event["action"] in ("open", "close") and event["node"] == harness.config.node_id
    for event in anomaly_events:
        anomaly = next(item for item in anomalies if item["msg_id"] == event["msg_id"])
        assert event["score"] == anomaly["score"] and event["ts"] == anomaly["ts"] and event["is_anomaly"] is True
    metrics = harness.service.metrics
    assert metrics.value("sync_produced_messages_total", kind="event") == len(events)
    assert metrics.value("sync_info", role="producer", upstream_sync="on", summary_s="60") == 1


def test_summaries_follow_the_window_and_carry_state(make_harness):
    harness = make_harness(**SYNC_ON)
    harness.service.detector = FlagEveryOther()
    harness.clock.advance(60 - harness.clock() % 60)
    start = harness.clock()
    first = harness.reading(20.0, msg_id="run.d1.1")
    harness.clock.advance(1)
    harness.confirm(harness.commands()[0])
    harness.clock.advance(1)
    harness.reading(26.0, msg_id="run.d1.2", temp_c=30.0)
    harness.reading(40.0, device="d2", msg_id="run.d2.1")
    harness.service.tick()
    assert sync_messages(harness, "summary") == []
    harness.clock.advance(58)
    harness.service.tick()
    summaries = {message["device_id"]: message for message in sync_messages(harness, "summary")}
    assert set(summaries) == {"d1", "d2"}
    d1 = summaries["d1"]
    assert d1["window_start"] == start and d1["window_end"] == start + 60
    assert d1["count"] == 2 and d1["anomalies"] == 1 and d1["actuator_state"] == "open"
    assert d1["fields"]["soil_moisture"] == {"count": 2, "min": 20.0, "mean": 23.0, "max": 26.0}
    assert d1["fields"]["temp_c"] == {"count": 2, "min": first["temp_c"], "mean": 25.0, "max": 30.0}
    assert summaries["d2"]["actuator_state"] is None and summaries["d2"]["count"] == 1
    harness.clock.advance(120)
    harness.service.tick()
    assert len(sync_messages(harness, "summary")) == 2


def test_sync_outputs_do_not_change_the_existing_outputs(make_harness):
    plain = make_harness()
    synced = make_harness(**SYNC_ON)
    for harness in (plain, synced):
        harness.service.detector = FlagEveryOther()
        drive(harness)
    for topic in ("agri/cmd/+", "agri/results/fog", "agri/anomaly/+"):
        assert [m.payload for m in plain.broker.messages(topic)] == [m.payload for m in synced.broker.messages(topic)]
    for result in synced.results():
        schema.validate("results", result)
