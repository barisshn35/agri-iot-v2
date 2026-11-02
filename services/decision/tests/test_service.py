import json
import subprocess
import sys

import pytest

from agri_common import schema
from decision.anomaly import AnomalyDetector
from decision.config import ConfigError, load_config
from decision.service import DecisionService
from pathlib import Path


def test_command_msg_id_is_the_reading_msg_id(harness):
    reading = harness.reading(20.0, msg_id="reading-1")
    command = schema.validate("cmd", harness.commands()[0])
    assert command["msg_id"] == "reading-1" and command["action"] == "open"
    assert command["ts"] >= reading["ts"] - 0.001


def test_confirmation_produces_exactly_one_result(harness):
    reading = harness.reading(20.0, msg_id="r1")
    harness.clock.advance(0.5)
    t_decision = harness.commands()[0]["ts"]
    confirmation = harness.confirm(harness.commands()[0])
    results = harness.results()
    assert len(results) == 1
    result = schema.validate("results", results[0])
    assert result["msg_id"] == "r1" and result["arch"] == "fog"
    assert result["t_sensor"] == reading["ts"]
    assert result["t_decision"] == t_decision
    assert result["t_actuator"] == confirmation["ts"]


@pytest.mark.parametrize("mismatch", [{"action": "close"}, {"msg_id": "other"}])
def test_confirmation_must_match_action_and_msg_id(harness, mismatch):
    harness.reading(20.0)
    command = {**harness.commands()[0], **mismatch}
    harness.confirm(command)
    assert harness.results() == []
    assert harness.metric("decision_messages_total", kind="actuator", result="unmatched") == 1
    assert harness.service.pending


def test_duplicate_confirmation_gives_no_second_result(harness):
    harness.reading(20.0)
    command = harness.commands()[0]
    harness.confirm(command)
    harness.confirm(command)
    assert len(harness.results()) == 1
    assert harness.metric("decision_messages_total", kind="actuator", result="duplicate") == 1


def test_timeout_counts_gives_no_result_and_ignores_a_late_confirmation(make_harness):
    harness = make_harness(ACK_TIMEOUT_S="10")
    harness.reading(20.0)
    command = harness.commands()[0]
    harness.clock.advance(9.9)
    harness.service.tick()
    assert harness.metric("decision_ack_timeouts_total") == 0
    harness.clock.advance(0.2)
    harness.service.tick()
    assert harness.metric("decision_ack_timeouts_total") == 1
    harness.confirm(command)
    assert harness.results() == []
    assert harness.metric("decision_messages_total", kind="actuator", result="unmatched") == 1


def test_valve_state_is_restored_after_timeout_so_the_command_is_issued_again(make_harness):
    harness = make_harness(ACK_TIMEOUT_S="10")
    harness.reading(20.0, msg_id="first")
    harness.clock.advance(11)
    harness.reading(20.0, msg_id="second")
    assert [c["msg_id"] for c in harness.commands()] == ["first", "second"]
    harness.confirm(harness.commands()[1])
    assert [r["msg_id"] for r in harness.results()] == ["second"]


def test_no_conflicting_command_while_one_is_pending(harness):
    harness.reading(20.0)
    harness.clock.advance(70)
    harness.reading(50.0)
    assert len(harness.commands()) == 1


def test_duplicate_reading_is_processed_once(harness):
    reading = harness.reading(20.0, msg_id="same")
    harness.broker.inject("agri/sensors/d1", reading)
    assert len(harness.commands()) == 1
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 1
    assert harness.metric("decision_messages_total", kind="sensor", result="duplicate") == 1


def test_same_msg_id_on_another_device_is_not_a_duplicate(harness):
    harness.reading(20.0, device="d1", msg_id="same")
    harness.reading(20.0, device="d2", msg_id="same")
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 2


def test_old_reading_from_a_backlog_is_still_decided(harness):
    harness.clock.advance(3600)
    harness.reading(20.0, msg_id="old", ts=harness.clock() - 1800)
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 1
    assert [c["msg_id"] for c in harness.commands()] == ["old"]


def test_reading_older_than_the_newest_is_not_a_duplicate(harness):
    harness.reading(40.0, msg_id="newer")
    harness.reading(40.0, msg_id="older", ts=harness.clock() - 5)
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 2


def test_hold_time_uses_reading_time_during_a_fast_replay(harness):
    start = harness.clock()
    harness.clock.advance(1000)
    harness.reading(20.0, msg_id="a", ts=start)
    harness.confirm(harness.commands()[0])
    harness.reading(50.0, msg_id="b", ts=start + 10)
    assert len(harness.commands()) == 1
    harness.reading(50.0, msg_id="c", ts=start + 60)
    assert [c["msg_id"] for c in harness.commands()] == ["a", "c"]


def test_wrong_arch_rejected(harness):
    harness.reading(20.0, arch="cloud")
    assert harness.commands() == []
    assert harness.metric("decision_messages_total", kind="sensor", result="wrong_arch") == 1


def test_device_filter_selects_own_devices(make_harness):
    harness = make_harness(PLACEMENT="edge", EDGE_ID="edge1")
    harness.reading(20.0, device="vs-edge2-0001")
    harness.reading(20.0, device="vs-edge1-0001")
    assert len(harness.commands("vs-edge2-0001")) == 0
    assert len(harness.commands("vs-edge1-0001")) == 1
    assert harness.metric("decision_messages_total", kind="sensor", result="filtered") == 1


def test_invalid_input_is_counted_with_a_bounded_reason(harness):
    harness.broker.inject("agri/sensors/d1", b"{not json")
    harness.broker.inject("agri/sensors/d1", {"device_id": "d1"})
    harness.reading(20.0, device="d1", temp_c=500.0)
    message = harness.reading(20.0, device="d1")
    harness.broker.inject("agri/sensors/other", message)
    assert harness.metric("decision_messages_total", kind="sensor", result="rejected_bad_json") == 1
    assert harness.metric("decision_messages_total", kind="sensor", result="rejected_missing_field") == 1
    assert harness.metric("decision_messages_total", kind="sensor", result="rejected_bad_field") == 1
    assert harness.metric("decision_messages_total", kind="sensor", result="rejected_id_mismatch") == 1


def test_optional_sensor_fields_are_accepted(harness):
    harness.reading(40.0, soil_moisture_30=20.0, lux=10.0)
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 1


def test_decision_info_and_store_enabled_on(harness):
    assert harness.metric("decision_info", placement="fog", store_and_forward="on") == 1
    assert harness.metric("sf_store_enabled") == 1
    assert harness.metric("sf_queue_length") == 0


def test_decision_info_and_store_enabled_off(make_harness, tmp_path):
    harness = make_harness(DECISION_STORE_AND_FORWARD="off", SF_DB_PATH=str(tmp_path / "off.db"))
    assert harness.metric("decision_info", placement="fog", store_and_forward="off") == 1
    assert harness.metric("sf_store_enabled") == 0
    assert not (tmp_path / "off.db").exists()


def test_outputs_are_queued_while_the_link_is_down_when_on(harness):
    harness.reading(20.0, msg_id="r1")
    command = harness.commands()[0]
    harness.broker.inject("agri/actuator/d1", {
        "device_id": "d1", "arch": "fog", "ts": harness.clock(), "action": command["action"],
        "reason": "threshold", "decision_ms": 1.0, "msg_id": "r1",
    })
    assert len(harness.results()) == 1
    harness.clock.advance(70)
    harness.reading(50.0, msg_id="r2")
    assert harness.service.pending
    harness.client.drop()
    harness.service.on_confirmation("agri/actuator/d1", json.dumps({
        "device_id": "d1", "arch": "fog", "ts": harness.clock(), "action": "close",
        "reason": "threshold", "decision_ms": 1.0, "msg_id": "r2",
    }).encode())
    assert harness.metric("sf_queue_length") == 1
    harness.client.reconnect()
    harness.service.publisher.tick()
    assert [r["msg_id"] for r in harness.results()] == ["r1", "r2"]
    assert harness.metric("sf_queue_length") == 0


def test_outputs_are_lost_and_counted_while_the_link_is_down_when_off(make_harness):
    harness = make_harness(DECISION_STORE_AND_FORWARD="off")
    harness.reading(20.0, msg_id="r1")
    harness.client.drop()
    harness.service.on_confirmation("agri/actuator/d1", json.dumps({
        "device_id": "d1", "arch": "fog", "ts": harness.clock(), "action": "open",
        "reason": "threshold", "decision_ms": 1.0, "msg_id": "r1",
    }).encode())
    harness.client.reconnect()
    harness.service.publisher.tick()
    assert harness.results() == []
    assert harness.metric("sf_lost_messages_total") == 1
    assert harness.metric("decision_outputs_total", kind="results", outcome="lost") == 1


def test_devices_field_defaults_to_seen_devices_and_can_be_set(make_harness):
    seen = make_harness()
    seen.reading(40.0, device="a")
    seen.reading(20.0, device="b")
    seen.confirm(seen.commands()[0], device="b")
    assert seen.results()[0]["devices"] == 2


def test_devices_and_profile_come_from_the_environment(make_harness, tmp_path):
    harness = make_harness(EXPERIMENT_DEVICES="100", NET_PROFILE="bad", SF_DB_PATH=str(tmp_path / "x.db"))
    harness.reading(20.0)
    harness.confirm(harness.commands()[0])
    result = harness.results()[0]
    assert result["devices"] == 100 and result["profile"] == "poor"


def test_anomaly_message_after_training(tmp_path, make_harness):
    harness = make_harness()
    service = DecisionService(harness.config, harness.broker.client("second"), detector=AnomalyDetector(), clock=harness.clock, anomaly_inline=True)
    service.start(run_loop=False)
    for i in range(61):
        harness.clock.advance(1)
        harness.reading(40.0 + (i % 3) * 0.1, msg_id=f"a{i}")
    messages = harness.broker.payloads("agri/anomaly/d1")
    assert len(messages) == 1
    message = schema.validate("anomaly", messages[0])
    assert message["msg_id"] == "a60" and message["arch"] == "fog"
    assert service.metrics.value("decision_training_seconds_count") == 1
    assert service.metrics.value("decision_inference_seconds_count") == 1
    service.publisher.close()


def test_scoring_runs_on_its_worker_and_a_full_queue_is_counted(tmp_path, make_harness):
    harness = make_harness(ANOMALY_QUEUE_SIZE="1")
    service = DecisionService(harness.config, harness.broker.client("third"), detector=AnomalyDetector(), clock=harness.clock)
    service._submit_score({"device_id": "d", "soil_moisture": 1.0, "temp_c": 1.0, "humidity": 1.0, "msg_id": "m"})
    service._submit_score({"device_id": "d", "soil_moisture": 1.0, "temp_c": 1.0, "humidity": 1.0, "msg_id": "n"})
    assert service.metrics.value("decision_anomaly_dropped_total") == 1
    service.start(run_loop=False)
    service.stop()
    assert service._worker is None


def test_config_requires_placement_and_host():
    with pytest.raises(ConfigError):
        load_config({"MQTT_HOST": "h"})
    with pytest.raises(ConfigError):
        load_config({"PLACEMENT": "fog"})
    with pytest.raises(ConfigError):
        load_config({"PLACEMENT": "moon", "MQTT_HOST": "h"})
    with pytest.raises(ConfigError):
        load_config({"PLACEMENT": "fog", "MQTT_HOST": "h", "DECISION_STORE_AND_FORWARD": "true"})


def test_config_defaults():
    config = load_config({"PLACEMENT": "edge", "MQTT_HOST": "h", "EDGE_ID": "edge2"})
    assert config.mqtt.client_id == "decision-edge2"
    assert config.device_filter.patterns == ("vs-edge2-*",)
    assert config.metrics_port == 9108
    assert config.sf.enabled is True and config.sf.node == "decision-edge2"
    assert load_config({"PLACEMENT": "fog", "MQTT_HOST": "h"}).mqtt.client_id == "decision-fog"


def test_process_exits_with_2_on_bad_configuration():
    roots = [str(Path(__file__).resolve().parents[1]), *[str(Path(__file__).resolve().parents[2] / name) for name in ("common", "sfqueue")]]
    code = f"import sys; sys.path[:0] = {roots!r}; import runpy; runpy.run_module('decision', run_name='__main__')"
    process = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={"PLACEMENT": "moon", "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}, timeout=120)
    assert process.returncode == 2
    assert "PLACEMENT" in process.stderr


def test_device_initiated_close_lets_irrigation_resume(harness):
    harness.reading(20.0, msg_id="r1")
    harness.confirm(harness.commands()[0])
    assert harness.service.rule.state("d1").is_open
    harness.clock.advance(5)
    safety_close = {"action": "close", "msg_id": "r1.link_lost"}
    harness.confirm(safety_close)
    assert harness.results()[1:] == []
    assert not harness.service.rule.state("d1").is_open
    harness.clock.advance(61)
    harness.reading(20.0, msg_id="r2")
    assert [c["action"] for c in harness.commands()] == ["open", "open"]


def test_old_device_state_does_not_replace_newer_state(harness):
    harness.reading(20.0, msg_id="r1")
    harness.confirm(harness.commands()[0])
    changed_at = harness.service.rule.state("d1").changed_at
    harness.confirm({"action": "close", "msg_id": "old"}, ts=changed_at - 30)
    assert harness.service.rule.state("d1").is_open
