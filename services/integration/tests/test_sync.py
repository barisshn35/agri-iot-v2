import json

import pytest


def cloud_sync(bed):
    return [message for message in bed.cloud.messages("sync/#")]


def bodies(messages):
    return [json.loads(message.payload) for message in messages]


@pytest.mark.parametrize("placement", ["edge", "fog"])
def test_sync_reaches_the_cloud_through_the_fog_gateway(make_testbed, placement):
    bed = make_testbed(placement, sync=True)
    bed.run(140)
    bed.settle(15)
    bed.check_chain()
    bed.check_routing()
    forwarder = bed.forwarder()
    assert forwarder is not None and forwarder.config.node_id == "fog"
    at_cloud = cloud_sync(bed)
    assert at_cloud
    assert {message.sender for message in at_cloud} == {"gateway-fog-sync"}
    assert bed.cloud.messages("raw/#") == [] and bed.cloud.messages("agri/#") == []
    produced = bed.fog.messages("sync/#")
    producers = {message.sender for message in produced}
    if placement == "edge":
        assert producers == {"decision-edge1", "decision-edge2"}
        assert forwarder.config.role == "sync_forward"
    else:
        assert producers == {"decision-fog"}
        assert forwarder.config.role == "route"
    assert sorted(m.payload for m in at_cloud) == sorted(m.payload for m in produced)
    received = bodies(at_cloud)
    results = {result["msg_id"] for result in bed.results()}
    events = [body for body in received if body["kind"] == "event"]
    assert {event["msg_id"] for event in events if event["event"] == "result"} == results
    summaries = [body for body in received if body["kind"] == "summary"]
    assert summaries
    devices = {reading["device_id"] for reading in bed.readings_published()}
    assert {summary["device_id"] for summary in summaries} == devices
    assert all(summary["window_end"] - summary["window_start"] == 10 for summary in summaries)
    ids = [body["sync_id"] for body in received]
    assert len(ids) == len(set(ids))
    assert bed.decision_total("sync_produced_messages_total", kind="event") + bed.decision_total(
        "sync_produced_messages_total", kind="summary"
    ) == len(produced)


def test_cloud_placement_ignores_upstream_sync(make_testbed):
    bed = make_testbed("cloud", sync=True)
    bed.run(60)
    bed.settle()
    bed.check_chain()
    assert bed.forwarder() is None
    assert bed.cloud.messages("sync/#") == [] and bed.fog.messages("sync/#") == []


@pytest.mark.parametrize("placement", ["edge", "fog"])
def test_sync_off_sends_nothing_to_the_cloud(make_testbed, placement):
    bed = make_testbed(placement)
    bed.run(60)
    bed.settle()
    bed.check_routing()
    assert bed.forwarder() is None
    assert bed.cloud.messages() == [] and bed.fog.messages("sync/#") == []


@pytest.mark.parametrize("placement", ["edge", "fog"])
def test_outage_with_store_and_forward_delivers_every_sync_message_in_order(make_testbed, placement):
    bed = make_testbed(placement, sync=True)
    bed.run(30)
    upstream = bed.forwarder().sync.upstream
    upstream.drop()
    bed.run(60)
    queued = bed.forwarder().sync.publisher.queue_len
    assert queued > 0
    upstream.reconnect()
    bed.run(30)
    bed.settle(15)
    produced = [m.payload for m in bed.fog.messages("sync/#")]
    delivered = [m.payload for m in cloud_sync(bed)]
    assert delivered == produced
    metrics = bed.forwarder().metrics
    assert metrics.value("sync_lost_messages_total") == 0 and metrics.value("sync_drains_total") == 1
    bed.check_chain()


def test_outage_without_store_and_forward_drops_and_counts_sync(make_testbed):
    bed = make_testbed("fog", sync=True, store_and_forward=False)
    bed.run(30)
    upstream = bed.forwarder().sync.upstream
    upstream.drop()
    bed.run(60)
    upstream.reconnect()
    bed.run(30)
    bed.settle(15)
    produced = len(bed.fog.messages("sync/#"))
    delivered = len(cloud_sync(bed))
    lost = bed.forwarder().metrics.value("sync_lost_messages_total")
    assert lost > 0 and delivered + lost == produced
    assert bed.forwarder().metrics.value("sync_queue_length") == 0
