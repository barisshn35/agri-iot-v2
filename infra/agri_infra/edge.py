from __future__ import annotations

import argparse
import os
import re
import sys

from . import DEFAULT_INVENTORY, INFRA_DIR, promsd
from .inventory import Host, Inventory, InventoryError, load, load_raw, make_edge
from .netplan import NETPLAN_FILENAME, host_vars, render

DEFAULT_OUT = os.path.join(INFRA_DIR, "out")
COUNT_LINE = re.compile(r"^(  count: )(\d+)\s*$", re.M)


def compose_env(inventory: Inventory, host: Host) -> str:
    fog = inventory.one("fog")
    lines = [
        f"EDGE_ID={host.name}",
        f"NODE_ID={host.name}",
        f"FIELD_IP={host.ip('field')}",
        f"MGMT_IP={host.mgmt_ip}",
        f"MQTT_HOST={fog.ip('field')}",
        "MQTT_PORT=1883",
    ]
    return "\n".join(lines) + "\n"


def user_commands(host: Host) -> list[str]:
    return [
        f"broker/add-user.sh fog {host.name} edge-vm",
        f"broker/add-user.sh fog gateway-{host.name} gateway",
        f"broker/add-user.sh fog decision-{host.name} decision",
    ]


def plan(index: int, inventory_path: str | None = None) -> tuple[Inventory, Host, dict[str, str]]:
    raw = load_raw(inventory_path)
    count = int((raw.get("edges") or {}).get("count", 0))
    inventory = load(inventory_path, max(count, index))
    host = inventory.hosts.get(f"edge{index}") or make_edge(raw, inventory.networks, index)
    files = {
        "hostname": host.name + "\n",
        os.path.join("netplan", NETPLAN_FILENAME): render(host_vars(inventory, host)),
        "edge.env": compose_env(inventory, host),
    }
    return inventory, host, files


def write_files(root: str, host: Host, files: dict[str, str]) -> str:
    out = os.path.join(root, host.name)
    for relative, content in files.items():
        path = os.path.join(out, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
    return out


def raise_count(index: int, inventory_path: str | None = None) -> bool:
    path = inventory_path or DEFAULT_INVENTORY
    with open(path, encoding="utf-8", newline="") as handle:
        text = handle.read()
    match = COUNT_LINE.search(text)
    if match is None:
        raise InventoryError("edges.count line not found, expected block style '  count: N'")
    if int(match.group(2)) >= index:
        return False
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(COUNT_LINE.sub(rf"\g<1>{index}", text, count=1))
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="edge-new", description="Files of Edge VM edge<k>")
    parser.add_argument("index", type=int)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--inventory")
    parser.add_argument("--targets-dir", default=promsd.DEFAULT_OUT)
    parser.add_argument("--update-inventory", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.index < 1:
        print("ERROR: k must be at least 1", file=sys.stderr)
        return 2
    try:
        _, host, files = plan(args.index, args.inventory)
        if args.dry_run:
            for relative, content in files.items():
                print(f"--- {host.name}/{relative.replace(os.sep, '/')}")
                print(content, end="")
            if args.update_inventory:
                print(f"--- would raise edges.count to at least {args.index} and regenerate targets")
        else:
            print(f"OUT={write_files(args.out, host, files)}")
            if args.update_inventory:
                raise_count(args.index, args.inventory)
                promsd.main([*(["--inventory", args.inventory] if args.inventory else []), "--out-dir", args.targets_dir])
    except (InventoryError, OSError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    print(f"NAME={host.name}")
    print("Create the broker users on the Fog VM:")
    for line in user_commands(host):
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
