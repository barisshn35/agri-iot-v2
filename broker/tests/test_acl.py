import re
from pathlib import Path

import pytest

import mosq_users
from mqttmodel import Acl, BASE

REPO = BASE.parent
CONTRACT = REPO / "docs" / "message-contract.md"

ROLES = {
    "fog": {"device", "edge-vm", "gateway", "decision", "monitor", "exporter"},
    "cloud": {"device", "edge-vm", "gateway", "decision", "monitor", "router", "hub", "exporter"},
    "hub": {"device", "gateway", "decision", "monitor", "exporter", "hub", "nodewatch"},
}
USERS = {
    "device": "n1",
    "edge-vm": "edge1",
    "gateway": "gateway-fog",
    "decision": "decision-fog",
    "monitor": "monitor",
    "router": "router",
    "hub": "hub",
    "exporter": "exporter",
    "nodewatch": "nodewatch",
}
DEVICE = "vs-edge1-0001"
OTHER = "vs-edge2-0001"
UPLINK = ["sensors", "actuator", "power", "status"]
RAW_KINDS = [*UPLINK, "cmd"]
AGRI_KINDS = ["sensors", "actuator", "anomaly", "power", "status", "cmd"]
KEYS = (DEVICE, OTHER, "n1", "n2", "router", "hub", "fieldfog", "nodewatch", "gateway-fog", "gateway-hub", "decision-fog")
EDGES = ("edge1", "edge2")
RESULTS = {f"agri/results/{arch}" for arch in ("edge", "fog", "cloud")}
SYS = "$SYS/broker/uptime"


def universe():
    topics = {SYS, "agri/other", "other/topic", "raw/agri"} | RESULTS
    for key in KEYS:
        topics |= agri(AGRI_KINDS, KEYS) | {f"raw/agri/{kind}/{key}" for kind in RAW_KINDS} | {f"field/config/{key}"}
        for edge in EDGES:
            topics |= raw_edge(edge, RAW_KINDS, key)
    return sorted(topics)


def raw_edge(edge, kinds, key):
    return {f"raw/agri/{edge}/{kind}/{key}" for kind in kinds}


def raw_all_edges(kinds, keys=KEYS):
    return {topic for edge in EDGES for key in keys for topic in raw_edge(edge, kinds, key)}


def agri(kinds, keys=KEYS):
    return {f"agri/{kind}/{key}" for kind in kinds for key in keys}


MONITOR_READ = agri(["sensors", "actuator", "anomaly", "power", "status"]) | RESULTS
DECISION_READ = agri(["sensors", "actuator"])
DECISION_WRITE = agri(["cmd", "anomaly"]) | {"agri/status/decision-fog"}
HUB_STATUS = ("n1", "n2", "hub", "fieldfog", "nodewatch", "gateway-hub")

EXPECTED = {
    ("fog", "device"): (raw_all_edges(["cmd"], ("n1",)), raw_all_edges(UPLINK, ("n1",))),
    ("fog", "edge-vm"): (
        {f"raw/agri/edge1/cmd/{key}" for key in KEYS},
        {topic for key in KEYS for topic in raw_edge("edge1", UPLINK, key)},
    ),
    ("fog", "gateway"): (raw_all_edges(UPLINK) | agri(["cmd"]), raw_all_edges(["cmd"]) | agri(UPLINK)),
    ("fog", "decision"): (DECISION_READ, DECISION_WRITE | {"agri/results/edge", "agri/results/fog"}),
    ("fog", "monitor"): (MONITOR_READ, set()),
    ("fog", "exporter"): ({SYS}, set()),
    ("cloud", "device"): (set(), set()),
    ("cloud", "edge-vm"): (set(), set()),
    ("cloud", "gateway"): (agri(["cmd"]), agri(UPLINK)),
    ("cloud", "decision"): (DECISION_READ, DECISION_WRITE | {"agri/results/cloud"}),
    ("cloud", "monitor"): (MONITOR_READ, set()),
    ("cloud", "router"): (set(), {"agri/status/router"}),
    ("cloud", "hub"): (
        {"agri/cmd/n1", "agri/cmd/n2"},
        agri(["sensors", "actuator", "power"], ("n1", "n2")) | agri(["status"], HUB_STATUS),
    ),
    ("cloud", "exporter"): ({SYS}, set()),
    ("hub", "device"): ({"raw/agri/cmd/n1", "field/config/n1"}, {f"raw/agri/{kind}/n1" for kind in UPLINK}),
    ("hub", "gateway"): (
        {f"raw/agri/{kind}/{key}" for kind in UPLINK for key in KEYS} | agri(["cmd"]),
        {f"raw/agri/cmd/{key}" for key in KEYS} | agri(UPLINK),
    ),
    ("hub", "decision"): (DECISION_READ, DECISION_WRITE | {"agri/results/fog"}),
    ("hub", "monitor"): (MONITOR_READ, set()),
    ("hub", "exporter"): ({SYS}, set()),
    ("hub", "hub"): (set(), {"agri/status/hub", "agri/status/fieldfog", "field/config/n1", "field/config/n2"}),
    ("hub", "nodewatch"): ({f"raw/agri/status/{key}" for key in KEYS}, {"agri/status/nodewatch"}),
}


def build(tier, role):
    user = USERS[role]
    return user, Acl.parse(mosq_users.build_acl(tier, {user: role}))


@pytest.mark.parametrize("tier", ROLES)
def test_role_files_are_exactly_the_defined_roles(tier):
    assert set(mosq_users.available_roles(tier)) == ROLES[tier]


def test_expected_table_covers_every_role():
    assert set(EXPECTED) == {(tier, role) for tier, roles in ROLES.items() for role in roles}


@pytest.mark.parametrize("tier,role", sorted(EXPECTED))
def test_every_topic_is_allowed_or_denied_as_expected(tier, role):
    user, acl = build(tier, role)
    readable, writable = EXPECTED[(tier, role)]
    for topic in universe():
        assert acl.can_receive(user, topic) == (topic in readable), f"{tier}/{role} read {topic}"
        assert acl.can_publish(user, topic) == (topic in writable), f"{tier}/{role} write {topic}"


def test_universe_contains_every_topic_shape_of_the_contract():
    text = CONTRACT.read_text(encoding="utf-8")
    shapes = re.findall(r"^\| `(agri/[a-z]+)/<[a-z_]+>` \|", text, re.M)
    assert set(shapes) == {"agri/sensors", "agri/actuator", "agri/anomaly", "agri/power", "agri/status", "agri/results", "agri/cmd"}
    topics = universe()
    for shape in shapes:
        assert any(topic.startswith(shape + "/") for topic in topics), shape
    raw_shapes = set(re.findall(r"`<prefix>/([a-z]+)/<", text))
    assert raw_shapes == set(RAW_KINDS)
    for kind in raw_shapes:
        assert f"raw/agri/edge1/{kind}/{DEVICE}" in topics
        assert f"raw/agri/{kind}/n1" in topics
    assert "`raw/agri/<EDGE_ID>`" in text


def service_constant(path, name):
    return re.search(rf'^{name} = "([^"]+)"', (REPO / path).read_text(encoding="utf-8"), re.M).group(1)


def test_real_decision_subscriptions_are_granted():
    sensors = service_constant("services/decision/decision/service.py", "SENSORS")
    actuator = service_constant("services/decision/decision/service.py", "ACTUATOR")
    for tier in ROLES:
        user, acl = build(tier, "decision")
        assert acl.can_subscribe(user, sensors)
        assert acl.can_subscribe(user, actuator)


def test_real_gateway_subscriptions_are_granted():
    command = service_constant("services/gateway/gateway/service.py", "CMD_FILTER")
    for tier in ROLES:
        user, acl = build(tier, "gateway")
        assert acl.can_subscribe(user, command)
    user, acl = build("fog", "gateway")
    for prefix in ("raw/agri/+", "raw/agri/edge1"):
        for kind in UPLINK:
            assert acl.can_subscribe(user, f"{prefix}/{kind}/+")
    user, acl = build("hub", "gateway")
    for kind in UPLINK:
        assert acl.can_subscribe(user, f"raw/agri/{kind}/+")


def test_status_node_of_decision_matches_its_user():
    acl = Acl.parse(mosq_users.build_acl("fog", {"decision-edge1": "decision"}))
    assert acl.can_publish("decision-edge1", "agri/status/decision-edge1")
    assert not acl.can_publish("decision-edge1", "agri/status/decision-edge2")


def test_vsensors_subscription_stays_inside_its_own_prefix():
    acl = Acl.parse(mosq_users.build_acl("fog", {"edge1": "edge-vm"}))
    assert acl.can_subscribe("edge1", "raw/agri/edge1/cmd/+")
    assert not acl.can_subscribe("edge1", "raw/agri/edge2/cmd/+")
    assert not acl.can_subscribe("edge1", "raw/agri/+/cmd/+")


def test_edge_vm_scales_to_any_edge_number():
    acl = Acl.parse(mosq_users.build_acl("fog", {"edge37": "edge-vm"}))
    assert acl.can_publish("edge37", "raw/agri/edge37/sensors/vs-edge37-0001")
    assert not acl.can_publish("edge37", "raw/agri/edge1/sensors/vs-edge1-0001")


def test_only_decision_issues_commands_and_results():
    for tier, role in EXPECTED:
        if role != "decision":
            user, acl = build(tier, role)
            assert not acl.can_publish(user, "agri/cmd/n1"), (tier, role)
            assert not acl.can_publish(user, "agri/results/fog"), (tier, role)


def test_no_grant_uses_a_broad_wildcard():
    for path in Path(BASE / "roles").rglob("*.acl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            assert line.split()[-1] not in ("#", "agri/#", "raw/#", "raw/agri/#"), (path, line)


def test_cloud_has_no_raw_namespace():
    for role in ROLES["cloud"]:
        user, acl = build("cloud", role)
        for topic in universe():
            if topic.startswith("raw/"):
                assert not acl.can_receive(user, topic)
                assert not acl.can_publish(user, topic)


def test_acl_is_deny_by_default_for_unknown_users():
    acl = Acl.parse(mosq_users.build_acl("fog", {"monitor": "monitor"}))
    assert not acl.can_receive("stranger", "agri/sensors/vs-edge1-0001")
    assert not acl.can_publish("stranger", "agri/sensors/vs-edge1-0001")


def test_generated_acl_has_no_comment_and_no_anonymous_grant():
    text = mosq_users.build_acl("cloud", {"router": "router", "hub": "hub"})
    assert "#" not in text
    assert text.splitlines()[0].startswith("user ")


SYNC_TOPICS = ("sync/event/vs-edge1-0001", "sync/summary/vs-edge1-0001")
SYNC_FILTERS = ("sync/event/+", "sync/summary/+")
SYNC_GRANTS = {
    ("fog", "decision"): "write",
    ("fog", "gateway"): "read",
    ("cloud", "gateway"): "write",
    ("cloud", "monitor"): "read",
}


def test_sync_filters_match_the_service_constants():
    text = (REPO / "services" / "common" / "agri_common" / "sync.py").read_text(encoding="utf-8")
    assert service_constant("services/common/agri_common/sync.py", "ROOT") == "sync"
    assert 'KINDS = ("event", "summary")' in text


@pytest.mark.parametrize("tier", ROLES)
def test_sync_topics_are_granted_only_along_the_sync_path(tier):
    for role in sorted(ROLES[tier]):
        user, acl = build(tier, role)
        grant = SYNC_GRANTS.get((tier, role))
        for topic in SYNC_TOPICS:
            assert acl.can_publish(user, topic) == (grant == "write"), (tier, role, topic)
            assert acl.can_receive(user, topic) == (grant == "read"), (tier, role, topic)
        for filter_text in SYNC_FILTERS:
            assert acl.can_subscribe(user, filter_text) == (grant == "read"), (tier, role, filter_text)
