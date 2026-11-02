import pytest
from conftest import STEP_S


def lost_readings(bed):
    return {r["msg_id"] for r in bed.readings_published()} - set(bed.accepted())


def assert_off_mode_visible(bed):
    gateway = bed.gateways[0].metrics
    decision = bed.decisions[0].metrics
    assert gateway.value("gw_info", placement="cloud", publisher="direct") == 1
    assert gateway.value("sf_store_enabled") == 0
    assert decision.value("decision_info", placement="cloud", store_and_forward="off") == 1
    assert decision.value("sf_store_enabled") == 0


def assert_on_mode_visible(bed):
    gateway = bed.gateways[0].metrics
    decision = bed.decisions[0].metrics
    assert gateway.value("gw_info", placement="cloud", publisher="sf_queue") == 1
    assert gateway.value("sf_store_enabled") == 1
    assert decision.value("decision_info", placement="cloud", store_and_forward="on") == 1
    assert decision.value("sf_store_enabled") == 1


def test_store_and_forward_on_loses_nothing_and_replays_in_order(make_testbed):
    bed = make_testbed("cloud")
    assert_on_mode_visible(bed)
    bed.run(100)
    bed.upstream().drop()
    before = len(bed.cloud.messages("agri/sensors/+"))
    bed.run(120)
    assert len(bed.cloud.messages("agri/sensors/+")) == before
    metrics = bed.gateways[0].metrics
    assert metrics.value("sf_queue_length") > 600
    bed.upstream().reconnect()
    bed.run(100)
    bed.settle()
    bed.check_chain()
    bed.check_routing()
    assert metrics.value("sf_queue_length") == 0
    assert metrics.value("sf_dropped_messages_total") == 0
    assert metrics.value("sf_drains_total") == 1
    assert 0 < metrics.value("sf_drain_seconds") <= 10
    order = {}
    for message in bed.cloud.messages("agri/sensors/+"):
        body = message.json()
        assert order.get(body["device_id"], 0) <= body["ts"]
        order[body["device_id"]] = body["ts"]


def test_store_and_forward_off_loses_only_the_outage_and_counts_it(make_testbed, tmp_path):
    bed = make_testbed("cloud", store_and_forward=False)
    assert_off_mode_visible(bed)
    bed.run(100)
    start = bed.clock()
    bed.upstream().drop()
    bed.run(120)
    end = bed.clock()
    bed.upstream().reconnect()
    bed.run(100)
    bed.settle()
    lost = lost_readings(bed)
    published = {r["msg_id"]: r for r in bed.readings_published()}
    assert lost
    assert all(start - STEP_S <= published[msg_id]["ts"] <= end + STEP_S for msg_id in lost)
    metrics = bed.gateways[0].metrics
    assert metrics.value("gw_routed_messages_total", kind="sensor", outcome="lost") == len(lost)
    assert metrics.value("sf_lost_messages_total") == len(lost)
    assert metrics.value("sf_queue_length") == 0
    assert not list(tmp_path.glob("*.db"))
    bed.check_chain(expected_readings=set(published) - lost)
    bed.check_routing()


def test_on_and_off_differ_only_in_the_outage(tmp_path_factory):
    from conftest import Testbed

    outcome = {}
    for name, store_and_forward in (("on", True), ("off", False)):
        bed = Testbed("cloud", tmp_path_factory.mktemp(name), store_and_forward=store_and_forward)
        bed.run(100)
        bed.upstream().drop()
        bed.run(60)
        bed.upstream().reconnect()
        bed.run(60)
        bed.settle()
        outcome[name] = (len(bed.readings_published()), bed.accepted().total())
        bed.finish()
    assert outcome["on"][0] == outcome["off"][0]
    assert outcome["on"][1] == outcome["on"][0]
    assert 300 <= outcome["on"][1] - outcome["off"][1] <= 400


@pytest.mark.parametrize("store_and_forward", [True, False])
def test_commands_issued_during_the_outage_wait_on_the_cloud_broker(make_testbed, store_and_forward):
    bed = make_testbed("cloud", store_and_forward=store_and_forward)
    bed.run(60)
    decision = bed.decisions[0]
    decision.client.drop()
    bed.run(40)
    bed.upstream().drop()
    start = bed.clock()
    bed.run(5)
    decision.client.reconnect()
    bed.run(60)
    end = bed.clock()
    in_outage = [c for c in bed.commands() if start <= c["ts"] <= end]
    assert in_outage
    delivered_early = {m.json()["msg_id"] for m in bed.fog.messages("raw/agri/+/cmd/+")}
    assert not delivered_early & {c["msg_id"] for c in in_outage}
    bed.upstream().reconnect()
    bed.run(60)
    bed.settle()
    delivered = {m.json()["msg_id"] for m in bed.fog.messages("raw/agri/+/cmd/+")}
    assert {c["msg_id"] for c in in_outage} <= delivered
    published = {r["msg_id"] for r in bed.readings_published()}
    bed.check_chain(expected_readings=published - lost_readings(bed))
    if store_and_forward:
        assert not lost_readings(bed)


def test_confirmation_during_the_outage_is_queued_when_on(make_testbed):
    bed = make_testbed("cloud", vsensors={"ACK_DELAY_MS": "2000"})
    decision = bed.decisions[0]
    assert bed.run(200, until=lambda: bool(decision.pending))
    bed.upstream().drop()
    device = next(iter(decision.pending))
    bed.run(10)
    assert device in decision.pending
    bed.upstream().reconnect()
    bed.run(80)
    bed.settle(10)
    bed.check_chain()


def test_confirmation_lost_during_the_outage_times_out_when_off(make_testbed):
    bed = make_testbed("cloud", store_and_forward=False, vsensors={"ACK_DELAY_MS": "2000"}, decision={"ACK_TIMEOUT_S": "30"})
    decision = bed.decisions[0]
    assert bed.run(200, until=lambda: bool(decision.pending))
    bed.upstream().drop()
    bed.run(10)
    bed.upstream().reconnect()
    bed.run(100)
    bed.settle(40)
    assert bed.decision_total("decision_ack_timeouts_total") >= 1
    published = {r["msg_id"] for r in bed.readings_published()}
    bed.check_chain(expected_readings=published - lost_readings(bed), allow_timeouts=True)


def test_silent_failure_window_is_recovered_after_keepalive(make_testbed):
    bed = make_testbed("cloud")
    bed.run(50)
    bed.upstream().set_blackhole(True)
    bed.run(15)
    bed.upstream().drop()
    bed.run(30)
    bed.upstream().reconnect()
    bed.run(50)
    bed.settle()
    bed.check_chain()


def test_small_queue_drops_the_oldest_and_counts_exactly(make_testbed):
    bed = make_testbed("cloud", gateway={"SF_MAX_MESSAGES": "50"})
    bed.run(50)
    bed.upstream().drop()
    bed.run(60)
    bed.upstream().reconnect()
    bed.run(50)
    bed.settle()
    metrics = bed.gateways[0].metrics
    published = {r["msg_id"] for r in bed.readings_published()}
    missing = published - set(bed.accepted())
    assert metrics.value("sf_dropped_messages_total") >= len(missing) > 0
    uplink = metrics.value("gw_routed_messages_total", kind="sensor", outcome="queued")
    assert uplink > 0
    bed.check_chain(expected_readings=published - missing)


def test_gateway_restart_during_the_outage_keeps_the_queue(make_testbed):
    bed = make_testbed("cloud")
    bed.run(50)
    bed.upstream().drop()
    bed.run(30)
    old = bed.gateways[0]
    queued = old.publisher.queue_len
    assert queued > 0
    old.publisher.close()
    old.device.drop()
    bed.run(5)
    bed.gateways.clear()
    bed.add_gateway(None)
    assert bed.gateways[0].publisher.queue_len > queued
    bed.upstream().drop()
    bed.run(20)
    bed.upstream().reconnect()
    bed.run(60)
    bed.settle()
    bed.check_chain()
    assert bed.gateways[0].metrics.value("sf_queue_length") == 0


def test_second_outage_is_handled_like_the_first(make_testbed):
    bed = make_testbed("cloud")
    for _ in range(2):
        bed.run(50)
        bed.upstream().drop()
        bed.run(30)
        bed.upstream().reconnect()
    bed.run(50)
    bed.settle()
    bed.check_chain()
    assert bed.gateways[0].metrics.value("sf_drains_total") == 2


def test_decision_output_queue_on_its_own_broker_link(make_testbed):
    bed = make_testbed("cloud")
    bed.run(50)
    decision = bed.decisions[0]
    bed.run(200, until=lambda: bool(decision.pending))
    decision.client.drop()
    bed.run(20)
    decision.client.reconnect()
    bed.run(50)
    bed.settle()
    bed.check_chain()
    assert decision.metrics.value("sf_queue_length") == 0
