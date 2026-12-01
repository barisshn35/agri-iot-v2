from __future__ import annotations

import argparse
import ipaddress
import sys
from dataclasses import dataclass, field

import yaml

from . import DEFAULT_INVENTORY

ROLES = ("access", "monitoring", "cloud", "fog", "router", "edge")
EXPERIMENT_NETS = ("field", "wan_a", "wan_b")
ROLE_NETS = {
    "access": (),
    "monitoring": (),
    "cloud": ("wan_b",),
    "fog": ("field", "wan_a"),
    "router": ("wan_a", "wan_b"),
    "edge": ("field",),
}


class InventoryError(ValueError):
    pass


@dataclass
class Route:
    to: str
    via: str
    net: str


@dataclass
class Host:
    name: str
    role: str
    index: int | None = None
    mgmt_ip: str = ""
    interfaces: dict[str, str] = field(default_factory=dict)
    addresses: dict[str, str] = field(default_factory=dict)
    routes: list[Route] = field(default_factory=list)

    def ip(self, net: str) -> str | None:
        address = self.addresses.get(net)
        return address.split("/")[0] if address else None


@dataclass
class Inventory:
    raw: dict
    networks: dict[str, ipaddress.IPv4Network]
    hosts: dict[str, Host]

    @property
    def mgmt(self) -> dict:
        return self.raw["networks"]["mgmt"]

    def by_role(self, role: str) -> list[Host]:
        found = [host for host in self.hosts.values() if host.role == role]
        return sorted(found, key=lambda host: (host.index or 0, host.name))

    def one(self, role: str) -> Host:
        found = self.by_role(role)
        if len(found) != 1:
            raise InventoryError(f"expected exactly one {role} VM, found {len(found)}")
        return found[0]

    def named(self, key: str) -> Host:
        name = self.raw.get(key)
        if name not in self.hosts:
            raise InventoryError(f"{key} {name!r} is not a VM in the inventory")
        return self.hosts[name]

    @property
    def ntp_server(self) -> Host:
        return self.named("ntp_server")

    @property
    def access_host(self) -> Host:
        return self.named("access_host")

    def edges(self) -> list[Host]:
        return self.by_role("edge")


def nth_host(network: ipaddress.IPv4Network, offset: int) -> ipaddress.IPv4Address:
    address = ipaddress.IPv4Address(int(network.network_address) + offset)
    if address not in network or address in (network.network_address, network.broadcast_address):
        raise InventoryError(f"offset {offset} is outside the usable range of {network}")
    return address


def load_raw(path: str | None = None) -> dict:
    with open(path or DEFAULT_INVENTORY, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise InventoryError("inventory must be a mapping")
    return data


def parse_networks(raw: dict) -> dict[str, ipaddress.IPv4Network]:
    try:
        networks = {name: ipaddress.IPv4Network(entry["cidr"]) for name, entry in raw["networks"].items()}
    except (KeyError, TypeError, ValueError) as error:
        raise InventoryError(f"networks: {error}") from error
    for name in (*EXPERIMENT_NETS, "mgmt", "vpn"):
        if name not in networks:
            raise InventoryError(f"networks.{name} missing")
    if not raw["networks"]["mgmt"].get("gateway"):
        raise InventoryError("networks.mgmt.gateway is required")
    return networks


def finish(raw: dict, networks: dict, host: Host, override: dict) -> None:
    interfaces = dict((raw.get("interfaces") or {}).get(host.role) or {})
    interfaces.update(override.get("interfaces") or {})
    wanted = (*ROLE_NETS[host.role], "mgmt")
    for net in wanted:
        if net not in interfaces:
            raise InventoryError(f"{host.name}: no interface name for network {net!r}")
    host.interfaces = {net: interfaces[net] for net in wanted}
    if len(set(host.interfaces.values())) != len(host.interfaces):
        raise InventoryError(f"{host.name}: two networks share one interface: {host.interfaces}")
    mgmt = networks["mgmt"]
    if not host.mgmt_ip or ipaddress.IPv4Address(host.mgmt_ip) not in mgmt:
        raise InventoryError(f"{host.name}: mgmt_ip {host.mgmt_ip!r} is not in {mgmt}")
    host.addresses["mgmt"] = f"{host.mgmt_ip}/{mgmt.prefixlen}"


def make_edge(raw: dict, networks: dict, index: int, override: dict | None = None) -> Host:
    if index < 1:
        raise InventoryError("edge index must be at least 1")
    override = override or {}
    edges = raw.get("edges") or {}
    host = Host(name=override.get("name") or f"edge{index}", role="edge", index=index)
    field_net = networks["field"]
    host.mgmt_ip = override.get("mgmt_ip") or str(nth_host(networks["mgmt"], int(edges.get("mgmt_base", 20)) + index))
    host.addresses["field"] = f"{nth_host(field_net, int(edges.get('field_base', 10)) + index)}/{field_net.prefixlen}"
    finish(raw, networks, host, override)
    return host


def load(path: str | None = None, edge_count: int | None = None) -> Inventory:
    raw = load_raw(path)
    networks = parse_networks(raw)
    offsets = raw.get("addresses") or {}
    hosts: dict[str, Host] = {}
    explicit: dict[int, dict] = {}
    for vm in raw.get("vms") or []:
        role = vm.get("role")
        if role not in ROLES:
            raise InventoryError(f"vm {vm.get('name')!r}: unknown role {role!r}")
        if role == "edge":
            if not vm.get("index"):
                raise InventoryError(f"edge vm {vm.get('name')!r} needs an index")
            explicit[int(vm["index"])] = vm
            continue
        host = Host(name=vm["name"], role=role, mgmt_ip=vm.get("mgmt_ip") or "")
        for net in ROLE_NETS[role]:
            offset = (offsets.get(role) or {}).get(net)
            if offset is None:
                raise InventoryError(f"addresses.{role}.{net} missing")
            host.addresses[net] = f"{nth_host(networks[net], int(offset))}/{networks[net].prefixlen}"
        finish(raw, networks, host, vm)
        if host.name in hosts:
            raise InventoryError(f"duplicate vm name {host.name}")
        hosts[host.name] = host
    count = edge_count if edge_count is not None else int((raw.get("edges") or {}).get("count", 0))
    if count < 0:
        raise InventoryError("edges.count must not be negative")
    for index in sorted(set(range(1, count + 1)) | set(explicit)):
        edge = make_edge(raw, networks, index, explicit.get(index))
        if edge.name in hosts:
            raise InventoryError(f"duplicate vm name {edge.name}")
        hosts[edge.name] = edge
    inventory = Inventory(raw=raw, networks=networks, hosts=hosts)
    add_routes(inventory)
    check_unique(inventory)
    return inventory


def add_routes(inventory: Inventory) -> None:
    access = inventory.hosts.get(inventory.raw.get("access_host"))
    if access is not None and access.role != "monitoring":
        for monitoring in inventory.by_role("monitoring"):
            monitoring.routes.append(Route(str(inventory.networks["vpn"]), access.mgmt_ip, "mgmt"))
    routers = inventory.by_role("router")
    if not routers:
        return
    router = routers[0]
    for fog in inventory.by_role("fog"):
        fog.routes.append(Route(str(inventory.networks["wan_b"]), router.ip("wan_a"), "wan_a"))
    for cloud in inventory.by_role("cloud"):
        cloud.routes.append(Route(str(inventory.networks["wan_a"]), router.ip("wan_b"), "wan_b"))
        cloud.routes.append(Route(str(inventory.networks["field"]), router.ip("wan_b"), "wan_b"))


def check_unique(inventory: Inventory) -> None:
    seen: dict[str, str] = {}
    for host in inventory.hosts.values():
        for address in host.addresses.values():
            ip = address.split("/")[0]
            if ip in seen:
                raise InventoryError(f"address {ip} used by both {seen[ip]} and {host.name}")
            seen[ip] = host.name


def export_values(inventory: Inventory) -> dict[str, str]:
    raw = inventory.raw
    networks = inventory.networks
    values = {
        "MGMT_CIDR": str(networks["mgmt"]),
        "FIELD_CIDR": str(networks["field"]),
        "WAN_A_CIDR": str(networks["wan_a"]),
        "WAN_B_CIDR": str(networks["wan_b"]),
        "VPN_CIDR": str(networks["vpn"]),
        "MGMT_GATEWAY": inventory.mgmt["gateway"],
        "MONITORING_IP": inventory.one("monitoring").mgmt_ip,
        "ACCESS_IP": inventory.access_host.mgmt_ip,
        "ACCESS_HOST": inventory.access_host.name,
        "ACCESS_ROLE": inventory.access_host.role,
        "NTP_IP": inventory.ntp_server.mgmt_ip,
        "WIREGUARD_PORT": str(raw.get("wireguard_port", 51820)),
        "MONITOR_DOCKER_CIDR": str(raw.get("monitor_docker_cidr", "")),
        "FOG_MONITOR_PORT": str(raw["fog_monitor_listener_port"]),
        "NODE_EXPORTER_PORT": str(raw["metrics_ports"]["node"]),
        "CADVISOR_PORT": str(raw["metrics_ports"]["cadvisor"]),
    }
    hub = raw.get("field_hub") or {}
    access_on_monitoring = inventory.access_host.role == "monitoring"
    values.update(
        {
            "HUB_VPN_IP": str(hub.get("vpn_ip") or ""),
            "HUB_WG_IF": str(hub.get("wg_interface") or "wg0"),
            "HUB_FIELD_CIDR": str(hub.get("field_cidr") or ""),
            "HUB_FIELD_IP": str(hub.get("field_ip") or ""),
            "HUB_FIELD_GATEWAY": str(hub.get("field_gateway") or ""),
            "HUB_DHCP_POOL": " ".join(str(value) for value in hub.get("dhcp_pool") or []),
            "HUB_NODE_IPS": " ".join(f"{node['name']}={node['ip']}" for node in hub.get("nodes") or []),
            "HUB_MONITOR_PORT": str(hub.get("monitor_listener_port", 1883)),
            "HUB_PUBLISHED_PORTS": " ".join(str(port) for port in hub.get("published_ports") or []),
            "HUB_MONITOR_SOURCE": str(nth_host(networks["vpn"], 1)) if access_on_monitoring else values["MONITORING_IP"],
            "ACCESS_ON_MONITORING": "1" if access_on_monitoring else "0",
        }
    )
    for role, ports in (raw.get("published_mgmt_ports") or {}).items():
        values[f"PUBLISHED_PORTS_{role.upper()}"] = " ".join(str(port) for port in ports)
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="inventory", description="Inventory values for shell scripts")
    parser.add_argument("command", choices=("export", "hosts"))
    parser.add_argument("--inventory")
    args = parser.parse_args(argv)
    try:
        inventory = load(args.inventory)
        if args.command == "export":
            for key, value in export_values(inventory).items():
                print(f"{key}='{value}'")
        else:
            for host in inventory.hosts.values():
                print(f"{host.name}\t{host.role}\t{host.mgmt_ip}")
    except (InventoryError, OSError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
