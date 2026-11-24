import json
from pathlib import Path

import pytest

from app import status

TOPOLOGY = json.loads((Path(__file__).resolve().parents[1] / "app" / "topology.json").read_text(encoding="utf-8"))


def all_targets(down=(), hub_up=False):
    rows = []
    for job, vms in TOPOLOGY["jobs"].items():
        for vm in vms:
            if vm == "hub":
                up = hub_up
            else:
                up = (job, vm) not in down and vm not in down
            rows.append({"job": job, "vm": vm, "up": up})
    return rows


def idle_targets(**kwargs):
    rows = all_targets(**kwargs)
    for row in rows:
        if row["job"] in ("decision", "gateway", "vsensors") and row["vm"] != "hub":
            row["up"] = False
    return rows


def run_targets(placement, down=(), hub_up=False):
    expected = TOPOLOGY["placement"]["services"][placement]
    rows = all_targets(hub_up=hub_up)
    for row in rows:
        if row["job"] in ("decision", "gateway", "vsensors") and row["vm"] != "hub":
            row["up"] = row["job"] in expected.get(row["vm"], [])
        if (row["job"], row["vm"]) in down or row["vm"] in down:
            row["up"] = False
    return rows


def current(phase="idle", placement=None, stale=False):
    return {"phase": phase, "active": phase != "idle", "placement": placement, "stale": stale,
            "profile": None, "run_id": None if phase == "idle" else "r1"}


def build(targets, cur, hub_seen=False, alerts=()):
    return status.build(TOPOLOGY, targets, cur, hub_seen=hub_seen, rule_alerts=list(alerts))


def vm_view(view, name):
    return next(vm for vm in view["vms"] if vm["vm"] == name)


def service(view, vm, job):
    return next(s for s in vm_view(view, vm)["services"] if s["job"] == job)["state"]


def test_idle_shows_every_placement_service_as_standby_without_alerts():
    view = build(idle_targets(), current())
    assert view["alerts"] == []
    assert view["mode"] == "idle"
    for vm, job in [("fog", "decision"), ("cloud", "decision"), ("edge1", "decision"), ("edge2", "decision"),
                    ("fog", "gateway"), ("edge1", "gateway"), ("edge2", "gateway"),
                    ("edge1", "vsensors"), ("edge2", "vsensors")]:
        assert service(view, vm, job) == "standby"
    assert view["hub"]["state"] == "not_provisioned"


def test_fog_run_with_fog_decision_down_raises_one_alert_on_fog():
    view = build(run_targets("fog", down={("decision", "fog")}), current("measure", "fog"))
    assert service(view, "fog", "decision") == "down"
    assert [(a["vm"], a["code"], a.get("job")) for a in view["alerts"]] == [("fog", "service_down", "decision")]
    assert view["groups"][0]["vm"] == "fog"


def test_edge_placement_with_cloud_decision_down_is_standby():
    view = build(run_targets("edge"), current("measure", "edge"))
    assert service(view, "cloud", "decision") == "standby"
    assert service(view, "edge1", "decision") == "running"
    assert view["alerts"] == []


def test_node_down_raises_one_alert_and_marks_its_services_unknown():
    view = build(idle_targets(down={"router"}), current())
    assert vm_view(view, "router")["health"] == "down"
    assert [(a["vm"], a["code"]) for a in view["alerts"]] == [("router", "node_down")]
    view = build(run_targets("fog", down={"fog"}), current("measure", "fog"))
    assert [a["code"] for a in view["alerts"]] == ["node_down"]
    assert service(view, "fog", "decision") == "unknown"
    assert view["alerts"][0]["severity"] == "critical"


def test_hub_not_provisioned_when_never_seen():
    view = build(idle_targets(), current(), hub_seen=False)
    assert view["hub"]["state"] == "not_provisioned"
    assert vm_view(view, "hub")["health"] == "not_provisioned"
    assert all(s["state"] == "standby" for s in vm_view(view, "hub")["services"])
    assert view["alerts"] == []


def test_hub_up_then_unreachable():
    view = build(idle_targets(hub_up=True), current(), hub_seen=False)
    assert view["hub"]["state"] == "up"
    assert view["hub"]["seen_now"] is True
    view = build(idle_targets(hub_up=False), current(), hub_seen=True)
    assert view["hub"]["state"] == "unreachable"
    assert vm_view(view, "hub")["health"] == "unreachable"
    assert view["alerts"] == []


def test_hub_services_follow_the_placement_only_when_the_hub_is_up():
    rows = run_targets("fog", hub_up=True)
    for row in rows:
        if row["vm"] == "hub" and row["job"] == "decision":
            row["up"] = False
    view = build(rows, current("measure", "fog"), hub_seen=True)
    assert service(view, "hub", "decision") == "down"
    assert ("hub", "service_down") in [(a["vm"], a["code"]) for a in view["alerts"]]


def test_transition_phase_raises_no_service_alert():
    view = build(idle_targets(), current("services", "fog"))
    assert view["mode"] == "transition"
    assert service(view, "fog", "decision") == "standby"
    assert view["alerts"] == []


@pytest.mark.parametrize("cur", [current("measure", "fog", stale=True), current("unknown")])
def test_stale_or_unknown_state_raises_no_service_alert(cur):
    view = build(idle_targets(), cur)
    assert view["mode"] == "unknown"
    assert view["alerts"] == []


def test_cadvisor_down_is_never_an_alert():
    view = build(run_targets("fog", down={("cadvisor", "fog")}), current("measure", "fog"))
    assert service(view, "fog", "cadvisor") == "standby"
    assert view["alerts"] == []


def test_sync_gateway_is_optional_in_edge_placement():
    view = build(run_targets("edge"), current("measure", "edge"))
    assert service(view, "fog", "gateway") == "standby"
    rows = run_targets("edge")
    for row in rows:
        if (row["job"], row["vm"]) == ("gateway", "fog"):
            row["up"] = True
    assert service(build(rows, current("measure", "edge")), "fog", "gateway") == "running"


def test_rule_alerts_are_kept_except_the_ones_the_model_replaces():
    alerts = [
        {"name": "PlacementServiceDown", "severity": "info", "state": "firing", "vm": "fog", "target": ""},
        {"name": "TargetDown", "severity": "warning", "state": "firing", "vm": "hub", "target": ""},
        {"name": "ClockOffsetHigh", "severity": "warning", "state": "firing", "vm": "cloud", "target": ""},
        {"name": "FieldHeartbeatLost", "severity": "warning", "state": "firing", "vm": "hub", "target": "n1"},
        {"name": "BrokerDown", "severity": "critical", "state": "pending", "vm": "fog", "target": ""},
    ]
    view = build(idle_targets(), current(), alerts=alerts)
    assert [(a["vm"], a["code"], a["name"]) for a in view["alerts"]] == [
        ("cloud", "rule", "ClockOffsetHigh"), ("n1", "rule", "FieldHeartbeatLost"),
    ]


def test_groups_order_critical_first_and_count_standby():
    rows = run_targets("fog", down={("decision", "fog"), "router"})
    view = build(rows, current("measure", "fog"),
                 alerts=[{"name": "CpuStealHigh", "severity": "warning", "state": "firing", "vm": "edge1", "target": ""}])
    assert [g["vm"] for g in view["groups"]] == ["router", "fog", "edge1"]
    assert view["counts"]["unexpected"] == 3
    assert view["counts"]["standby"] > 0


def _standby_outside(view, skip):
    return sum(1 for vm in view["vms"] if vm["vm"] not in skip for s in vm["services"] if s["state"] == "standby")


def test_standby_count_leaves_out_an_unprovisioned_hub():
    view = build(idle_targets(), current())
    assert view["hub"]["state"] == "not_provisioned"
    assert view["counts"]["standby"] == _standby_outside(view, {"hub"})
    assert all(s["state"] == "standby" for s in vm_view(view, "hub")["services"])


def test_standby_count_includes_a_hub_that_is_up():
    rows = idle_targets(hub_up=True)
    for row in rows:
        if row["vm"] == "hub" and row["job"] in ("decision", "gateway"):
            row["up"] = False
    view = build(rows, current(), hub_seen=True)
    assert view["hub"]["state"] == "up"
    assert view["counts"]["standby"] == _standby_outside(view, set())
    assert _standby_outside(view, set()) > _standby_outside(view, {"hub"})


def test_vms_follow_topology_order_and_include_field_devices():
    view = build(idle_targets(), current())
    assert [vm["vm"] for vm in view["vms"]] == [n["name"] for n in TOPOLOGY["nodes"] if n["kind"] != "esp32"]
