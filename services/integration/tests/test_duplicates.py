import pytest
from conftest import PLACEMENTS


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_every_delivery_repeated_at_every_broker(make_testbed, placement):
    bed = make_testbed(placement)
    bed.fog.duplicate("#", copies=2)
    bed.cloud.duplicate("#", copies=2)
    bed.run(300)
    bed.settle()
    bed.check_chain()
    bed.check_routing()
    assert bed.gateway_total("gw_deduplicated_messages_total", kind="sensor") > 0
    assert bed.decision_total("decision_messages_total", kind="actuator", result="duplicate") > 0
    assert sum(f.metrics.value("vs_commands_duplicate_total") for f in bed.fleets) > 0
    assert bed.decision_total("decision_messages_total", kind="sensor", result="ok") == len(bed.readings_published())


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_gateway_publisher_retransmits_after_a_lost_puback(make_testbed, placement):
    bed = make_testbed(placement)
    bed.run(50)
    target = bed.gateways[0].target
    target.lose_next_pubacks(10)
    bed.run(10)
    assert target.unacked
    target.drop()
    target.reconnect()
    bed.run(120)
    bed.settle()
    delivered = bed.decision_broker.messages("agri/sensors/+", sender=target.client_id)
    assert sum(m.dup for m in delivered) > 0
    assert bed.decision_total("decision_messages_total", kind="sensor", result="duplicate") > 0
    bed.check_chain()


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_decision_link_redelivers_after_a_drop(make_testbed, placement):
    bed = make_testbed(placement)
    bed.run(50)
    for decision in bed.decisions:
        decision.client.drop()
    bed.run(30)
    assert bed.accepted().total() < len(bed.readings_published())
    for decision in bed.decisions:
        decision.client.reconnect()
    bed.run(50)
    bed.settle()
    bed.check_chain()


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_gateway_device_link_redelivers_after_a_drop(make_testbed, placement):
    bed = make_testbed(placement)
    bed.run(50)
    for gateway in bed.gateways:
        gateway.device.drop()
    bed.run(10)
    for gateway in bed.gateways:
        gateway.device.reconnect()
    bed.run(50)
    bed.settle()
    bed.check_chain()


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_lost_puback_on_a_drained_row_gives_one_result(make_testbed, placement):
    bed = make_testbed(placement)
    bed.run(60)
    for decision in bed.decisions:
        decision.client.drop()
    bed.run(30)
    for decision in bed.decisions:
        decision.client.lose_next_pubacks(3)
        decision.client.reconnect()
    bed.run(80)
    for decision in bed.decisions:
        decision.client.drop()
        decision.client.reconnect()
    bed.run(50)
    bed.settle()
    accepted = bed.accepted()
    assert all(count == 1 for count in accepted.values())
    ids = [r["msg_id"] for r in bed.results()]
    assert set(ids) == {c["msg_id"] for c in bed.commands()}
    assert bed.decision_total("decision_results_total") == len(set(ids))
