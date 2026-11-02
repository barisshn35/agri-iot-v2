import csv

import pytest
from conftest import PLACEMENTS

from agri_common import schema
from sfqueue import SFConfig


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_every_reading_once_and_every_command_one_result(make_testbed, placement):
    bed = make_testbed(placement)
    bed.run(300)
    bed.settle()
    bed.check_chain()
    bed.check_routing()
    assert bed.decision_total("decision_messages_total", kind="sensor", result="duplicate") == 0
    assert bed.decision_total("decision_results_total") == len(bed.results())
    assert len(bed.commands()) >= 6


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_command_msg_id_is_the_reading_msg_id(make_testbed, placement):
    bed = make_testbed(placement)
    bed.run(120)
    bed.settle()
    readings = {r["msg_id"]: r for r in bed.readings_published()}
    for message in bed.command_messages():
        device = message.topic.split("/")[-1]
        assert readings[message.json()["msg_id"]]["device_id"] == device
        assert set(message.json()) == {"action", "ts", "msg_id"}


def test_edge_decisions_handle_only_their_own_devices(make_testbed):
    bed = make_testbed("edge")
    bed.run(120)
    bed.settle()
    for edge, decision, gateway in zip(bed.edges, bed.decisions, bed.gateways):
        assert decision.accepted
        assert all(f".vs-{edge}-" in msg_id for msg_id in decision.accepted)
        assert decision.metrics.value("decision_messages_total", kind="sensor", result="filtered") > 0
        assert gateway.metrics.value("gw_commands_forwarded_total") > 0
    assert bed.gateways[0].metrics.value("gw_commands_dropped_total", reason="filtered") > 0


def test_cloud_placement_crosses_the_wan_with_commands_and_confirmations(make_testbed):
    bed = make_testbed("cloud")
    bed.run(120)
    bed.settle()
    assert bed.cloud.messages("agri/sensors/+", sender="gateway-fog-up")
    assert bed.cloud.messages("agri/actuator/+", sender="gateway-fog-up")
    assert bed.cloud.messages("agri/results/cloud", sender="decision-cloud")
    assert bed.fog.messages("raw/agri/+/cmd/+", sender="gateway-fog")


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_all_published_messages_match_their_schema(make_testbed, placement):
    bed = make_testbed(placement, anomaly=True, devices=2)
    bed.run(90)
    bed.settle()
    kinds = set()
    for broker in (bed.fog, bed.cloud):
        for message in broker.messages("#"):
            prefix = message.topic.rsplit("/", 2)[0]
            kind, _ = schema.split_topic(message.topic, prefix)
            schema.parse(kind, message.payload)
            kinds.add(kind)
    assert {"sensor", "cmd", "actuator", "results", "anomaly", "status"} <= kinds
    assert bed.decision_broker.messages("agri/anomaly/+")
    bed.check_chain()


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_anomaly_output_uses_the_reading_msg_id_once(make_testbed, placement):
    bed = make_testbed(placement, anomaly=True, devices=1, edges=("edge1",))
    bed.run(75)
    bed.settle()
    messages = bed.decision_broker.payloads("agri/anomaly/+")
    assert messages
    ids = [m["msg_id"] for m in messages]
    assert len(ids) == len(set(ids))
    assert set(ids) <= set(bed.accepted())


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_commands_alternate_per_device(make_testbed, placement):
    bed = make_testbed(placement, devices=2)
    bed.run(200)
    bed.settle()
    decided = sorted((c["msg_id"], c["action"]) for c in bed.commands())
    assert decided
    assert all(action in ("open", "close") for _, action in decided)
    per_device = {}
    for msg_id, action in sorted(decided, key=lambda item: int(item[0].rsplit(".", 1)[1])):
        per_device.setdefault(msg_id.split(".")[1], []).append(action)
    for actions in per_device.values():
        assert all(first != second for first, second in zip(actions, actions[1:]))


def test_decisions_do_not_depend_on_the_placement(tmp_path_factory):
    from conftest import Testbed

    decided = {}
    for placement in PLACEMENTS:
        bed = Testbed(placement, tmp_path_factory.mktemp(placement), devices=2)
        bed.run(200)
        bed.settle()
        decided[placement] = sorted((c["msg_id"], c["action"]) for c in bed.commands())
        bed.finish()
    assert decided["edge"] == decided["fog"] == decided["cloud"]
    assert decided["edge"]


def test_labels_are_written_per_edge_and_join_to_received_readings(make_testbed, tmp_path):
    bed = make_testbed("fog", vsensors={"ANOMALY_RATE": "0.2"})
    bed.run(100)
    bed.settle()
    for fleet in bed.fleets:
        fleet.labels.close()
    accepted = bed.accepted()
    for edge in bed.edges:
        with open(tmp_path / f"labels-{edge}.csv", newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        assert rows
        for row in rows:
            assert f"{row['run_id']}.{row['device_id']}.{row['seq']}" in accepted


def test_status_messages_carry_the_service_names(make_testbed):
    bed = make_testbed("cloud")
    bed.run(12)
    assert bed.cloud.messages("agri/status/gateway-fog")
    assert bed.cloud.messages("agri/status/decision-cloud")
    assert SFConfig().status_interval_s == 5.0
