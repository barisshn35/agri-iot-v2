import json
import random

from conftest import PREFIX, readings, run_fleet, settings

from agri_common import schema
from vsensors.models import MAX_OPEN_SIM_S, SyntheticModel

DEVICE = "vs-edge1-0001"
CMD = f"{PREFIX}/cmd/{DEVICE}"


def command(action="open", msg_id="m1", ts=1_760_000_030.0):
    return {"action": action, "ts": ts, "msg_id": msg_id}


def confirmations(broker):
    return broker.payloads(f"{PREFIX}/actuator/+")


def once(at, action):
    state = {"done": False}

    def during(fleet, broker, now):
        if now >= at and not state["done"]:
            state["done"] = True
            action(fleet, broker)

    return during


def test_confirmation_matches_the_contract_and_repeats_msg_id():
    _, broker, _ = run_fleet(during=once(30, lambda f, b: b.inject(CMD, command())))
    rows = confirmations(broker)
    assert len(rows) == 1
    body = schema.validate("actuator", rows[0])
    assert body["msg_id"] == "m1" and body["action"] == "open" and body["device_id"] == DEVICE
    assert body["arch"] == "fog" and body["reason"] == "threshold"
    assert body["ts"] >= 1_760_000_030.0


def test_confirmation_uses_the_actuation_clock_and_delay():
    values = settings(ack_delay_ms=2000.0)
    summary, broker, _ = run_fleet(values, during=once(30, lambda f, b: b.inject(CMD, command())))
    assert confirmations(broker)[0]["ts"] >= 1_760_000_032.0
    assert summary["confirmations"] == 1


def test_decision_ms_comes_from_the_reading_that_caused_the_command():
    def send(fleet, broker):
        latest = readings(broker)[-1]
        target = next(r for r in reversed(readings(broker)) if r["device_id"] == DEVICE)
        assert latest
        broker.inject(CMD, command(msg_id=target["msg_id"], ts=target["ts"] + 0.25))

    _, broker, _ = run_fleet(during=once(30, send))
    assert confirmations(broker)[0]["decision_ms"] == 250.0


def test_decision_ms_is_zero_for_an_unknown_reading():
    _, broker, _ = run_fleet(during=once(30, lambda f, b: b.inject(CMD, command(msg_id="unknown"))))
    assert confirmations(broker)[0]["decision_ms"] == 0.0


def test_redelivered_command_is_applied_once_and_confirmed_with_the_same_bytes():
    def send(fleet, broker):
        broker.inject(CMD, command())
        broker.inject(CMD, command())

    summary, broker, fleet = run_fleet(during=once(30, send))
    assert summary["commands"] == 1
    assert fleet.metrics.value("vs_commands_duplicate_total") == 1
    messages = broker.messages(f"{PREFIX}/actuator/+")
    assert len(messages) == 2 and messages[0].payload == messages[1].payload
    assert fleet.by_id[DEVICE].model.commands == 1


def test_commands_for_other_edges_and_bad_commands_are_ignored():
    def send(fleet, broker):
        broker.inject("raw/agri/edge2/cmd/vs-edge2-0001", command())
        broker.inject(f"{PREFIX}/cmd/vs-edge1-9999", command())
        broker.inject(CMD, {"action": "explode", "ts": 1_760_000_030.0, "msg_id": "x"})
        broker.inject(CMD, b"{bad")
        broker.inject(CMD, {"action": "open"})

    summary, broker, fleet = run_fleet(during=once(30, send))
    assert summary["commands"] == 0 and confirmations(broker) == []
    assert fleet.metrics.value("vs_commands_ignored_total") == 3


def test_fleet_soil_reacts_to_commands():
    values = settings(devices=2, duration_s=90, time_scale=60)

    def plan(fleet, broker, now):
        if 30 <= now < 30.1:
            broker.inject(CMD, command("open", "open-1"))
        if 50 <= now < 50.1:
            broker.inject(CMD, command("close", "close-1"))

    irrigated = readings(run_fleet(values, during=plan)[1])
    control = readings(run_fleet(values)[1])

    def soil(rows, device, low, high):
        start = rows[0]["ts"]
        selected = [r["soil_moisture"] for r in rows if r["device_id"] == device and low <= r["ts"] - start < high]
        return sum(selected) / len(selected)

    assert soil(irrigated, DEVICE, 0, 29) == soil(control, DEVICE, 0, 29)
    assert soil(irrigated, DEVICE, 48, 52) > soil(control, DEVICE, 48, 52) + 5
    other = "vs-edge1-0002"
    assert soil(irrigated, other, 40, 60) == soil(control, other, 40, 60)
    assert soil(irrigated, DEVICE, 80, 90) < soil(irrigated, DEVICE, 48, 52) + 0.5


def quiet_model(seed=1):
    return SyntheticModel(random.Random(seed), random.Random(seed + 1))


def test_soil_dries_without_irrigation():
    model = quiet_model()
    start = model.soil
    model.step(48 * 3600)
    assert model.wilting < model.soil < start - 5


def test_open_raises_close_stops():
    model = quiet_model()
    model.step(3600)
    before = model.soil
    model.command("open", 3600)
    model.step(3600 + 15 * 60)
    wet = model.soil
    assert wet > before + 5
    model.command("close", 3600 + 15 * 60)
    model.step(3600 + 60 * 60)
    assert model.soil < wet <= model.saturation


def test_valve_closes_itself():
    model = quiet_model()
    model.command("open", 0)
    model.step(MAX_OPEN_SIM_S + 10)
    assert not model.valve_open


def test_daily_cycle():
    model = SyntheticModel(random.Random(3), random.Random(4), sim_start_hour=0.0)
    _, temp_3, humidity_3 = model.step(3 * 3600)
    _, temp_15, humidity_15 = model.step(15 * 3600)
    assert temp_15 > temp_3 + 6 and humidity_15 < humidity_3 - 10


def test_payload_is_plain_json():
    _, broker, _ = run_fleet(settings(devices=1, duration_s=3))
    assert json.loads(broker.messages()[0].payload)["source"] == "virtual"
