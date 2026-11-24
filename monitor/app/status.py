from __future__ import annotations

from typing import Any

PLACEMENT_JOBS = ("decision", "gateway", "vsensors")
OPTIONAL_JOBS = ("cadvisor",)
RUNNING_PHASES = frozenset(("warmup", "measure", "outage", "recovery", "fleet_stop", "drain"))
REPLACED_RULES = frozenset(("PlacementServiceDown", "TargetDown"))
SEVERITY_RANK = {"critical": 0, "warning": 1}
TESTBED = "testbed"


def mode_of(current: dict[str, Any]) -> str:
    phase = current.get("phase")
    if phase == "idle":
        return "idle"
    if phase == "unknown" or current.get("stale"):
        return "unknown"
    if phase in RUNNING_PHASES and current.get("placement"):
        return "run"
    return "transition"


def _up_map(targets: list[dict[str, Any]]) -> dict[tuple[str, str], bool]:
    found: dict[tuple[str, str], bool] = {}
    for row in targets:
        key = (str(row.get("job", "")), str(row.get("vm", "")))
        found[key] = found.get(key, False) or bool(row.get("up"))
    return found


def _hub_state(topology: dict[str, Any], up: dict[tuple[str, str], bool], hub_seen: bool) -> dict[str, Any]:
    name = (topology.get("hub") or {}).get("name") or "hub"
    if not (topology.get("hub") or {}).get("vpn_ip"):
        return {"name": name, "state": "absent", "seen_now": False}
    now_up = up.get(("node", name), False)
    if now_up:
        return {"name": name, "state": "up", "seen_now": True}
    any_up = any(value for (job, vm), value in up.items() if vm == name)
    if hub_seen or any_up:
        return {"name": name, "state": "unreachable", "seen_now": any_up}
    return {"name": name, "state": "not_provisioned", "seen_now": False}


def _expected(topology: dict[str, Any], placement: str | None, vm: str, job: str) -> str:
    placement_table = topology.get("placement") or {}
    if not placement:
        return "no"
    if job in ((placement_table.get("services") or {}).get(placement) or {}).get(vm, []):
        return "yes"
    if job in ((placement_table.get("sync") or {}).get(placement) or {}).get(vm, []):
        return "optional"
    return "no"


def _service_state(job: str, vm: str, is_up: bool | None, vm_reachable: bool, mode: str, expected: str) -> str:
    if not vm_reachable:
        return "unknown" if is_up is None or not is_up else "running"
    if is_up:
        return "running"
    if job in PLACEMENT_JOBS and mode == "run" and expected == "yes":
        return "down"
    if job in PLACEMENT_JOBS or job in OPTIONAL_JOBS:
        return "standby"
    return "down"


def build(topology: dict[str, Any], targets: list[dict[str, Any]], current: dict[str, Any], *,
          hub_seen: bool, rule_alerts: list[dict[str, Any]], router_profile: str | None = None) -> dict[str, Any]:
    mode = mode_of(current)
    placement = current.get("placement") if mode == "run" else None
    up = _up_map(targets)
    hub = _hub_state(topology, up, hub_seen)
    jobs = topology.get("jobs") or {}
    alerts: list[dict[str, Any]] = []
    vms: list[dict[str, Any]] = []
    standby = 0
    for node in topology.get("nodes") or []:
        if node.get("kind") == "esp32":
            continue
        name = node["name"]
        is_hub = node.get("kind") == "hub"
        node_up = up.get(("node", name))
        if is_hub:
            health = hub["state"]
            reachable = health == "up"
        else:
            health = "unknown" if node_up is None else ("up" if node_up else "down")
            reachable = health != "down"
            if health == "down":
                alerts.append({"vm": name, "code": "node_down", "severity": "critical" if mode == "run" else "warning",
                               "source": "panel"})
        services = []
        for job, members in jobs.items():
            if job == "node" or name not in members:
                continue
            expected = _expected(topology, placement, name, job)
            if is_hub and not reachable:
                state = "standby"
            else:
                state = _service_state(job, name, up.get((job, name)), reachable, mode, expected)
            if state == "down":
                alerts.append({"vm": name, "code": "service_down", "job": job, "severity": "critical",
                               "source": "panel"})
            if state == "standby" and not (is_hub and health == "not_provisioned"):
                standby += 1
            services.append({"job": job, "state": state, "expected": expected == "yes"})
        vms.append({"vm": name, "role": node.get("role"), "layer": node.get("layer"), "health": health,
                    "services": services})
    expected_profile = current.get("profile")
    if mode == "run" and router_profile and expected_profile and router_profile != expected_profile:
        alerts.append({"vm": "router", "code": "profile_mismatch", "severity": "critical", "source": "panel",
                       "expected": expected_profile, "actual": router_profile})
    for rule in rule_alerts:
        if rule.get("state") != "firing" or rule.get("name") in REPLACED_RULES:
            continue
        alerts.append({"vm": rule.get("target") or rule.get("vm") or TESTBED, "code": "rule", "name": rule.get("name"),
                       "severity": rule.get("severity") or "info", "source": "rule"})
    return {
        "mode": mode,
        "phase": current.get("phase"),
        "placement": placement,
        "hub": hub,
        "vms": vms,
        "alerts": alerts,
        "groups": _groups(alerts),
        "counts": {"unexpected": len(alerts), "standby": standby},
    }


def _groups(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for alert in alerts:
        grouped.setdefault(alert["vm"], []).append(alert)
    order = list(grouped)
    groups = [
        {"vm": vm, "severity": min((a["severity"] for a in items), key=lambda s: SEVERITY_RANK.get(s, 2)),
         "alerts": items}
        for vm, items in grouped.items()
    ]
    groups.sort(key=lambda g: (SEVERITY_RANK.get(g["severity"], 2), order.index(g["vm"])))
    return groups
