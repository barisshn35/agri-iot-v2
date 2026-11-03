from __future__ import annotations

import argparse
import os
import string
import sys

from . import INFRA_DIR
from .inventory import Host, Inventory, InventoryError, load

NETPLAN_DIR = os.path.join(INFRA_DIR, "netplan")
TEMPLATE_DIR = os.path.join(NETPLAN_DIR, "templates")
NETPLAN_FILENAME = "60-agri-iot.yaml"
DEFAULT_OUT = os.path.join(INFRA_DIR, "out", "netplan")


def host_vars(inventory: Inventory, host: Host) -> dict[str, str]:
    mgmt = inventory.mgmt
    values = {
        "HOSTNAME": host.name,
        "ROLE": host.role,
        "MGMT_IF": host.interfaces["mgmt"],
        "MGMT_ADDR": host.addresses["mgmt"],
        "MGMT_GW": mgmt["gateway"],
        "MGMT_DNS": ", ".join(mgmt.get("dns") or []),
        "MGMT_EXTRA_ROUTES": "".join(f"\n        - to: {route.to}\n          via: {route.via}" for route in host.routes if route.net == "mgmt"),
    }
    for net in ("field", "wan_a", "wan_b"):
        key = net.upper()
        values[f"{key}_NET"] = str(inventory.networks[net])
        if net in host.interfaces:
            values[f"{key}_IF"] = host.interfaces[net]
            values[f"{key}_ADDR"] = host.addresses[net]
    routers = inventory.by_role("router")
    if routers:
        values["ROUTER_WAN_A_IP"] = routers[0].ip("wan_a")
        values["ROUTER_WAN_B_IP"] = routers[0].ip("wan_b")
    return values


def template(name: str) -> string.Template:
    with open(os.path.join(TEMPLATE_DIR, name), encoding="utf-8") as handle:
        return string.Template(handle.read())


def render(values: dict[str, str]) -> str:
    block = template("_mgmt.tmpl").substitute(values).rstrip("\n")
    return template(f"{values['ROLE']}.yaml.tmpl").substitute({**values, "MGMT_BLOCK": block})


def write_host(inventory: Inventory, host: Host, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{host.name}.yaml")
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(render(host_vars(inventory, host)))
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="netplan-render", description="Render netplan files from the inventory")
    parser.add_argument("hosts", nargs="*")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--inventory")
    parser.add_argument("--edges", type=int)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.all and not args.hosts:
        parser.error("give VM names or --all")
    try:
        inventory = load(args.inventory, args.edges)
        names = sorted(inventory.hosts) if args.all else args.hosts
        for name in names:
            if name not in inventory.hosts:
                raise InventoryError(f"unknown VM {name!r}")
            host = inventory.hosts[name]
            if args.dry_run:
                print(f"--- {name}")
                print(render(host_vars(inventory, host)), end="")
            else:
                print(f"{name}: {write_host(inventory, host, args.out)}")
    except (InventoryError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
