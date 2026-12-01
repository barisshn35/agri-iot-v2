from __future__ import annotations

import argparse
import ipaddress
import re
import sys
from pathlib import Path

import yaml

FIELD = Path(__file__).resolve().parent.parent
REPO = FIELD.parent
TEMPLATE = Path(__file__).resolve().parent / "agri-field.rsc.example"
NODES = ("n1", "n2")
RE_MAC = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
RE_SAFE = re.compile(r"[A-Za-z0-9 ._~@%+=:,-]+")
PLACEHOLDER = re.compile(r"@[A-Z0-9_]+@")


class RenderError(Exception):
    pass


def read_secret(path: str, what: str, low: int, high: int) -> str:
    text = Path(path).read_text(encoding="utf-8").splitlines()
    value = text[0].strip() if text else ""
    if not low <= len(value) <= high or not RE_SAFE.fullmatch(value):
        raise RenderError(f"{what} in {path} needs {low} to {high} characters from letters, digits, space and ._~@%+=:,-")
    return value


def channel_frequency(channel: int) -> int:
    if not 1 <= channel <= 13:
        raise RenderError("channel must be 1 to 13")
    return 2407 + 5 * channel


def load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise RenderError(f"{path} is not a YAML mapping")
    return data


def node_values(env: dict) -> dict[str, str]:
    macs = env.get("node_macs") or {}
    ips = env.get("node_ips") or {}
    if set(macs) != set(NODES) or set(ips) != set(NODES):
        raise RenderError("the environment file needs node_macs and node_ips for n1 and n2")
    values = {}
    for node in NODES:
        mac = str(macs[node]).strip()
        if not RE_MAC.fullmatch(mac):
            raise RenderError(f"node_macs.{node}: {mac!r} is not a MAC address")
        values[f"{node.upper()}_MAC"] = mac.upper()
        values[f"{node.upper()}_IP"] = str(ipaddress.IPv4Address(str(ips[node]).strip()))
    return values


def render(env_path: Path, inventory_path: Path | None, ssid: str, psk: str, user_password: str, channel: int, dns: str) -> str:
    env = load_yaml(env_path)
    if env.get("field_ap") != "mikrotik":
        raise RenderError(f"{env_path} has field_ap {env.get('field_ap')!r}, the .rsc is for field_ap mikrotik")
    if inventory_path is None:
        inventory_path = Path(str(env.get("inventory", "../infra/inventory.yml")))
        if not inventory_path.is_absolute():
            inventory_path = env_path.resolve().parent / inventory_path
    hub = load_yaml(inventory_path).get("field_hub") or {}
    network = ipaddress.IPv4Network(str(hub["field_cidr"]))
    hub_ip = ipaddress.IPv4Address(str(hub["field_ip"]))
    gateway = ipaddress.IPv4Address(str(hub["field_gateway"]))
    pool = [int(value) for value in hub["dhcp_pool"]]
    base = str(network.network_address).rsplit(".", 1)[0]
    values = {
        "AP_IP": str(gateway),
        "PREFIX": str(network.prefixlen),
        "NETWORK": str(network),
        "HUB_IP": str(hub_ip),
        "POOL_START": f"{base}.{pool[0]}",
        "POOL_END": f"{base}.{pool[1]}",
        "FREQUENCY": str(channel_frequency(channel)),
        "DNS": str(ipaddress.IPv4Address(dns)),
        "SSID": ssid,
        "PSK": psk,
        "HUB_USER_PASSWORD": user_password,
        **node_values(env),
    }
    for node in NODES:
        address = ipaddress.IPv4Address(values[f"{node.upper()}_IP"])
        if address not in network:
            raise RenderError(f"node_ips.{node} {address} is outside {network}")
        if pool[0] <= int(str(address).rsplit(".", 1)[1]) <= pool[1]:
            raise RenderError(f"node_ips.{node} {address} is inside the DHCP pool, keep reservations outside {values['POOL_START']}-{values['POOL_END']}")
    text = TEMPLATE.read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace(f"@{key}@", value)
    left = sorted(set(PLACEHOLDER.findall(text)))
    if left:
        raise RenderError(f"placeholders left: {', '.join(left)}")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="render_rsc.py", description="Fill agri-field.rsc.example from the field environment file")
    parser.add_argument("--env", required=True, help="experiments/env-field.yml with field_ap mikrotik, node_macs and node_ips")
    parser.add_argument("--inventory", help="inventory file, default the one the environment file names")
    parser.add_argument("--ssid-file", required=True)
    parser.add_argument("--psk-file", required=True)
    parser.add_argument("--user-password-file", required=True, help="password of the agri-hub user, SSH logins use the key")
    parser.add_argument("--channel", type=int, default=6)
    parser.add_argument("--dns", default="1.1.1.1")
    parser.add_argument("--out", required=True, help="output .rsc, outside the repository")
    args = parser.parse_args(argv)
    out = Path(args.out).resolve()
    if REPO in out.parents:
        print(f"error: {out} is inside the repository, the .rsc holds the Wi-Fi password", file=sys.stderr)
        return 2
    try:
        text = render(
            Path(args.env),
            Path(args.inventory) if args.inventory else None,
            read_secret(args.ssid_file, "the SSID", 1, 32),
            read_secret(args.psk_file, "the WPA2 password", 8, 63),
            read_secret(args.user_password_file, "the agri-hub password", 12, 64),
            args.channel,
            args.dns,
        )
    except (RenderError, OSError, KeyError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    out.write_text(text, encoding="utf-8", newline="\n")
    out.chmod(0o600)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
