from __future__ import annotations

import argparse
import json
import os
import sys

from . import INFRA_DIR
from .inventory import Host, Inventory, InventoryError, load

DEFAULT_OUT = os.path.join(INFRA_DIR, "prometheus", "targets")
JOB_ROLES = {
    "node": ("access", "monitoring", "router", "fog", "cloud", "edge"),
    "cadvisor": ("fog", "cloud", "edge"),
    "mosquitto-exporter": ("fog", "cloud"),
    "decision": ("fog", "cloud", "edge"),
    "gateway": ("fog", "edge"),
    "vsensors": ("edge",),
    "nodewatch": (),
}
HUB_JOBS = ("node", "cadvisor", "mosquitto-exporter", "decision", "gateway", "nodewatch")
ROLE_ORDER = {role: position for position, role in enumerate(("access", "monitoring", "router", "fog", "cloud", "edge"))}


def group(host: Host, port: int) -> dict:
    return {"targets": [f"{host.mgmt_ip}:{port}"], "labels": {"vm": host.name, "role": host.role}}


def job_targets(inventory: Inventory, job: str) -> list[dict]:
    port = int(inventory.raw["metrics_ports"][job])
    hosts = sorted(
        (host for host in inventory.hosts.values() if host.role in JOB_ROLES[job]),
        key=lambda host: (ROLE_ORDER[host.role], host.index or 0, host.name),
    )
    groups = [group(host, port) for host in hosts]
    hub = inventory.raw.get("field_hub") or {}
    if job in HUB_JOBS and hub.get("vpn_ip"):
        groups.append({"targets": [f"{hub['vpn_ip']}:{port}"], "labels": {"vm": hub.get("name", "hub"), "role": "hub"}})
    return groups


def all_targets(inventory: Inventory) -> dict[str, list[dict]]:
    return {job: job_targets(inventory, job) for job in JOB_ROLES}


def text_of(groups: list[dict]) -> str:
    return json.dumps(groups, indent=2) + "\n"


def write_atomic(path: str, text: str) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(temporary, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gen-targets", description="Prometheus file_sd targets from the inventory")
    parser.add_argument("--inventory")
    parser.add_argument("--edges", type=int)
    parser.add_argument("--out-dir", default=DEFAULT_OUT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        targets = all_targets(load(args.inventory, args.edges))
    except (InventoryError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    if not args.dry_run:
        os.makedirs(args.out_dir, exist_ok=True)
    for job, groups in targets.items():
        path = os.path.join(args.out_dir, f"{job}.json")
        if args.dry_run:
            print(f"--- {job}.json")
            print(text_of(groups), end="")
        else:
            write_atomic(path, text_of(groups))
            print(f"{len(groups)} targets: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
