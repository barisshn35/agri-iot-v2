from __future__ import annotations

import argparse
import json
import os
import sys

from . import INFRA_DIR
from .inventory import Inventory, InventoryError, load
from .promsd import all_targets, write_atomic

REPO_DIR = os.path.dirname(INFRA_DIR)
DEFAULT_OUT = os.path.join(REPO_DIR, "monitor", "app", "topology.json")
PLACEMENT_TABLE = os.path.join(INFRA_DIR, "compose", "placement.tsv")
SYNC_TABLE = os.path.join(INFRA_DIR, "compose", "placement-sync.tsv")
LAYERS = ("field", "edge", "fog", "wan", "cloud", "mgmt")
ROLE_LAYER = {"edge": "edge", "fog": "fog", "router": "wan", "cloud": "cloud", "monitoring": "mgmt", "access": "mgmt"}
PLACEMENT_JOBS = ("decision", "gateway", "vsensors")


def read_table(path: str) -> list[list[str]]:
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) == 3 and parts[0]:
                rows.append(parts)
    return rows


def placement_services(inventory: Inventory, placement_path: str, sync_path: str) -> dict:
    roles = {host.name: host.role for host in inventory.hosts.values()}
    hub = inventory.raw.get("field_hub") or {}
    if hub.get("vpn_ip"):
        roles[hub.get("name", "hub")] = "hub"
    result: dict[str, dict[str, list[str]]] = {}
    for placement, role, services in read_table(placement_path):
        wanted = [name for name in services.split() if name in PLACEMENT_JOBS]
        for vm, vm_role in roles.items():
            if vm_role == role:
                result.setdefault(placement, {})[vm] = wanted
    sync: dict[str, dict[str, list[str]]] = {}
    if os.path.exists(sync_path):
        for placement, role, services in read_table(sync_path):
            wanted = [name for name in services.split() if name in PLACEMENT_JOBS]
            for vm, vm_role in roles.items():
                if vm_role == role:
                    sync.setdefault(placement, {})[vm] = wanted
    return {"services": result, "sync": sync}


def nodes_of(inventory: Inventory) -> list[dict]:
    order = {"access": 0, "monitoring": 1, "router": 2, "fog": 3, "cloud": 4, "edge": 5}
    hosts = sorted(inventory.hosts.values(), key=lambda host: (order[host.role], host.index or 0, host.name))
    nodes = [
        {
            "name": host.name,
            "role": host.role,
            "kind": "vm",
            "layer": ROLE_LAYER[host.role],
            "mgmt_ip": host.mgmt_ip,
            "addresses": {net: host.ip(net) for net in sorted(host.addresses) if net != "mgmt"},
        }
        for host in hosts
    ]
    hub = inventory.raw.get("field_hub") or {}
    if hub.get("vpn_ip"):
        nodes.append(
            {
                "name": hub.get("name", "hub"),
                "role": "hub",
                "kind": "hub",
                "layer": "field",
                "mgmt_ip": hub["vpn_ip"],
                "addresses": {"field": hub.get("field_ip"), "vpn": hub["vpn_ip"]},
            }
        )
        for device in hub.get("nodes") or []:
            nodes.append(
                {
                    "name": device["name"],
                    "role": device["role"],
                    "kind": "esp32",
                    "layer": "field",
                    "mgmt_ip": None,
                    "addresses": {"field": device.get("ip")},
                }
            )
    return nodes


def links_of(inventory: Inventory, nodes: list[dict]) -> list[dict]:
    names = {node["name"] for node in nodes}
    fog = inventory.one("fog").name
    router = inventory.one("router").name
    cloud = inventory.one("cloud").name
    monitoring = inventory.one("monitoring").name
    links = [{"id": f"field-net:{edge.name}", "kind": "field-net", "a": edge.name, "b": fog} for edge in inventory.edges()]
    links.append({"id": "wan-a", "kind": "wan-a", "a": fog, "b": router})
    links.append({"id": "wan-b", "kind": "wan-b", "a": router, "b": cloud})
    for node in nodes:
        if node["kind"] == "vm" and node["name"] != monitoring:
            links.append({"id": f"mgmt-net:{node['name']}", "kind": "mgmt-net", "a": node["name"], "b": monitoring})
    hub = inventory.raw.get("field_hub") or {}
    hub_name = hub.get("name", "hub")
    if hub_name in names:
        links.append({"id": "wireguard", "kind": "wireguard", "a": hub_name, "b": inventory.access_host.name})
        for device in hub.get("nodes") or []:
            links.append({"id": f"wifi:{device['name']}", "kind": "wifi", "a": device["name"], "b": hub_name})
    return links


def jobs_of(inventory: Inventory) -> dict[str, list[str]]:
    return {job: [group["labels"]["vm"] for group in groups] for job, groups in all_targets(inventory).items()}


def topology(inventory: Inventory, placement_path: str = PLACEMENT_TABLE, sync_path: str = SYNC_TABLE) -> dict:
    nodes = nodes_of(inventory)
    hub = inventory.raw.get("field_hub") or {}
    return {
        "layers": list(LAYERS),
        "nodes": nodes,
        "links": links_of(inventory, nodes),
        "jobs": jobs_of(inventory),
        "placement": placement_services(inventory, placement_path, sync_path),
        "hub": {"name": hub.get("name", "hub"), "vpn_ip": hub.get("vpn_ip")},
    }


def text_of(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gen-topology", description="Panel topology from the inventory")
    parser.add_argument("--inventory")
    parser.add_argument("--edges", type=int)
    parser.add_argument("--out")
    parser.add_argument("--out-dir")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.out:
        args.out = os.path.join(args.out_dir, "topology.json") if args.out_dir else DEFAULT_OUT
    try:
        data = topology(load(args.inventory, args.edges))
    except (InventoryError, KeyError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    if args.dry_run:
        print(text_of(data), end="")
        return 0
    write_atomic(args.out, text_of(data))
    print(f"{len(data['nodes'])} nodes: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
