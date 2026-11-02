from conftest import CLOUD_ENV, sensor

COMMAND = {"action": "open", "ts": 1_760_000_000.0, "msg_id": "m1"}


def test_fog_command_returns_on_the_edge_prefix_the_device_used(make_harness):
    h = make_harness()
    h.send("raw/agri/edge2/sensors/vs-edge2-0001", sensor(device="vs-edge2-0001"))
    h.fog.inject("agri/cmd/vs-edge2-0001", COMMAND)
    assert [m.json() for m in h.fog.messages("raw/agri/edge2/cmd/vs-edge2-0001")] == [COMMAND]
    assert h.fog.messages("raw/agri/edge1/cmd/+") == []


def test_prefix_is_derived_from_a_virtual_device_id_after_a_gateway_restart(make_harness):
    h = make_harness()
    assert h.gateway.routes == {}
    h.fog.inject("agri/cmd/vs-edge3-0007", COMMAND)
    assert len(h.fog.messages("raw/agri/edge3/cmd/vs-edge3-0007")) == 1


def test_unknown_device_on_wildcard_prefix_is_dropped(make_harness):
    h = make_harness()
    h.fog.inject("agri/cmd/n1", COMMAND)
    assert h.metric("gw_commands_dropped_total", reason="unknown_device") == 1
    assert h.fog.messages("raw/#") == []


def test_edge_gateway_forwards_only_commands_of_its_devices(make_harness):
    h = make_harness(PLACEMENT="edge", EDGE_ID="edge1")
    h.fog.inject("agri/cmd/vs-edge1-0001", COMMAND)
    h.fog.inject("agri/cmd/vs-edge2-0001", {**COMMAND, "msg_id": "m2"})
    assert [m.topic for m in h.fog.messages("raw/agri/+/cmd/+")] == ["raw/agri/edge1/cmd/vs-edge1-0001"]
    assert h.metric("gw_commands_dropped_total", reason="filtered") == 1


def test_cloud_command_comes_from_the_cloud_broker(make_harness):
    h = make_harness(**CLOUD_ENV)
    h.cloud.inject("agri/cmd/vs-edge1-0001", COMMAND)
    assert len(h.fog.messages("raw/agri/edge1/cmd/vs-edge1-0001")) == 1
    h.fog.inject("agri/cmd/vs-edge1-0002", {**COMMAND, "msg_id": "m2"})
    assert h.fog.messages("raw/agri/edge1/cmd/vs-edge1-0002") == []


def test_command_published_during_an_outage_is_delivered_after_reconnect(make_harness):
    h = make_harness(**CLOUD_ENV)
    h.target.drop()
    h.cloud.inject("agri/cmd/vs-edge1-0001", COMMAND)
    assert h.fog.messages("raw/#") == []
    h.target.reconnect()
    assert len(h.fog.messages("raw/agri/edge1/cmd/vs-edge1-0001")) == 1


def test_repeated_command_is_forwarded_once(make_harness):
    h = make_harness()
    h.fog.inject("agri/cmd/vs-edge1-0001", COMMAND)
    h.fog.inject("agri/cmd/vs-edge1-0001", COMMAND)
    assert h.metric("gw_commands_forwarded_total") == 1
    assert h.metric("gw_commands_dropped_total", reason="duplicate") == 1


def test_invalid_command_is_dropped(make_harness):
    h = make_harness()
    h.fog.inject("agri/cmd/vs-edge1-0001", {"action": "explode", "ts": 1_760_000_000.0, "msg_id": "m"})
    h.fog.inject("agri/cmd/vs-edge1-0001", {"action": "open"})
    assert h.metric("gw_commands_dropped_total", reason="bad_field") == 1
    assert h.metric("gw_commands_dropped_total", reason="missing_field") == 1
    assert h.fog.messages("raw/#") == []


def test_command_lost_while_device_link_is_down_can_be_redelivered(make_harness):
    h = make_harness(**CLOUD_ENV)
    h.device.drop()
    h.cloud.inject("agri/cmd/vs-edge1-0001", COMMAND)
    assert h.metric("gw_commands_dropped_total", reason="device_link_down") == 1
    h.device.reconnect()
    h.cloud.inject("agri/cmd/vs-edge1-0001", COMMAND)
    assert h.metric("gw_commands_forwarded_total") == 1
