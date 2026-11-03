import numpy as np
import pytest
from sklearn.ensemble import IsolationForest

from agri_common import schema
from decision.anomaly import AnomalyDetector
from decision.config import AnomalyConfig

N1 = {"soil_moisture_30": 33.0, "soil_temp_c": 18.0}
N2 = {"temp_c": 20.0, "humidity": 55.0, "pressure_hpa": 1010.0, "lux": 500.0, "rain": 2.0}


def send(harness, device, ts=None, **fields):
    harness.counter += 1
    message = {
        "device_id": device,
        "arch": harness.config.placement,
        "ts": ts if ts is not None else harness.clock(),
        "source": "esp32",
        "msg_id": f"{device}.1.1.{harness.counter}",
        **fields,
    }
    harness.broker.inject(f"agri/sensors/{device}", message)
    return message


def with_detector(harness):
    harness.service.detector = AnomalyDetector(AnomalyConfig(window=20, min_train=10, retrain_every=10, n_estimators=10))
    return harness


def test_n2_shaped_reading_gives_no_rule_decision_and_no_rule_state(harness):
    for _ in range(3):
        send(harness, "n2", **N2)
        harness.clock.advance(120)
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 3
    assert harness.commands() == []
    assert harness.service.rule.states == {}
    assert harness.service.pending == {}


def test_n1_shaped_reading_runs_the_rule(harness):
    message = send(harness, "n1", soil_moisture=20.0, **N1)
    command = harness.commands("n1")[0]
    assert (command["action"], command["msg_id"]) == ("open", message["msg_id"])


def test_reading_without_soil_keeps_an_open_valve_open(harness):
    send(harness, "n1", soil_moisture=20.0, **N1)
    harness.confirm(harness.commands("n1")[0], device="n1")
    harness.clock.advance(120)
    send(harness, "n1", **N1)
    assert harness.service.rule.state("n1").is_open is True
    assert len(harness.commands("n1")) == 1
    send(harness, "n1", soil_moisture=50.0, **N1)
    assert [command["action"] for command in harness.commands("n1")] == ["open", "close"]


def test_reading_without_soil_leaves_a_closed_valve_closed(harness):
    send(harness, "n1", soil_moisture=40.0, **N1)
    harness.clock.advance(120)
    send(harness, "n1", **N1)
    assert harness.service.rule.state("n1").is_open is False
    assert harness.commands("n1") == []


def test_reading_without_soil_while_a_command_is_pending(harness):
    send(harness, "n1", soil_moisture=20.0, **N1)
    send(harness, "n1", **N1)
    assert set(harness.service.pending) == {"n1"}
    assert len(harness.commands("n1")) == 1


@pytest.mark.parametrize("fields", [N1, N2, {"lux": 5.0}], ids=["n1_no_soil", "n2", "lux_only"])
def test_anomaly_scoring_never_crashes_on_a_reading_without_soil(harness, fields):
    with_detector(harness)
    for _ in range(25):
        send(harness, "x", **fields)
    assert harness.commands() == []


def test_n1_and_n2_get_their_own_models_on_the_fields_they_send(harness):
    with_detector(harness)
    for step in range(12):
        send(harness, "n1", soil_moisture=40.0 + step % 3, **N1)
        send(harness, "n2", **{**N2, "temp_c": 20.0 + step % 3})
    detector = harness.service.detector
    assert detector.devices["n1"].model.n_features_in_ == 3
    assert detector.devices["n2"].model.n_features_in_ == 2
    scored = harness.broker.payloads("agri/anomaly/+")
    assert {message["device_id"] for message in scored} == {"n1", "n2"}
    for message in scored:
        schema.validate("anomaly", message)


def test_virtual_shaped_readings_score_the_same_as_the_four_column_model(harness):
    config = AnomalyConfig(window=20, min_train=10, retrain_every=100, n_estimators=10)
    harness.service.detector = AnomalyDetector(config)
    readings = [(40.0 + step % 3, 20.0 + step % 2, 60.0 + step % 5) for step in range(14)]
    rows, previous = [], None
    for soil, temp, humidity in readings:
        rows.append([soil, temp, humidity, 0.0 if previous is None else soil - previous])
        previous = soil
    model = IsolationForest(n_estimators=10, contamination=config.contamination, random_state=config.seed).fit(np.asarray(rows[:10], dtype=float))
    expected = model.decision_function(np.asarray(rows[10:], dtype=float))
    for soil, temp, humidity in readings:
        send(harness, "vs-edge1-0001", soil_moisture=soil, temp_c=temp, humidity=humidity)
    assert harness.service.detector.devices["vs-edge1-0001"].model.n_features_in_ == 4
    scored = harness.broker.payloads("agri/anomaly/vs-edge1-0001")
    assert [message["score"] for message in scored] == pytest.approx(list(expected), abs=0)


def test_sensor_faults_is_not_a_measurement_for_the_rule_or_the_model(harness):
    with_detector(harness)
    for step in range(12):
        send(harness, "n1", soil_moisture=40.0 + step % 3, soil_moisture_30=33.0, sensor_faults=["soil_temp_c"])
    assert harness.service.detector.devices["n1"].model.n_features_in_ == 2
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 12


def test_reading_with_only_sensor_faults_is_rejected(harness):
    send(harness, "n1", sensor_faults=["soil_moisture"])
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 0
    assert harness.commands() == []


def test_failed_soil_probe_reading_runs_no_rule(harness):
    send(harness, "n1", soil_moisture_30=33.0, soil_temp_c=18.0, sensor_faults=["soil_moisture"])
    assert harness.metric("decision_messages_total", kind="sensor", result="ok") == 1
    assert harness.commands() == []
    assert harness.service.rule.states == {}


def test_field_set_change_mid_window_does_not_stop_the_service(harness):
    with_detector(harness)
    for step in range(12):
        send(harness, "n1", soil_moisture=40.0 + step % 3, temp_c=20.0)
    assert len(harness.broker.payloads("agri/anomaly/n1")) == 2
    send(harness, "n1", soil_moisture=41.0)
    assert len(harness.broker.payloads("agri/anomaly/n1")) == 2
    send(harness, "n1", soil_moisture=20.0)
    assert len(harness.commands("n1")) == 1
