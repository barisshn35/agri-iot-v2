from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

from agri_infra import inventory as inventory_module

from .field_matrix import WEAK_METHODS, WEAK_TXPOWER
from .envconfig import CLOUD_BROKER_PORT, EXPERIMENTS_DIR, Broker, EnvError, _broker_section, _section

HUB = "hub"
CLOUD = "cloud"
MONITORING = "monitoring"
DEFAULT_ENV_NAME = "env-field.yml"
TOP_KEYS = {"inventory", "data_dir", "wifi_if", "panel_internal_url", "ssh", "paths", "brokers", "weak_method", "weak_txpower_mbm", "weak_rssi_dbm",
            "field_ap", "field_if", "node_macs", "node_ips", "hub_label", "hub_power", "battery_gate", "battery_min_pct", "cpu_governor", "hub_profile"}
HUB_LABEL_DEFAULT = "desktop"
HUB_PROFILES = ("full", "constrained")
SWITCHES = ("auto", "on", "off")
RE_LABEL = re.compile(r"[a-z][a-z0-9_-]{0,15}")
DEFAULT_BATTERY_MIN_PCT = 40
FIELD_AP_HOSTAPD = "hostapd"
FIELD_AP_MIKROTIK = "mikrotik"
FIELD_AP_EXTERNAL = "external"
FIELD_APS = (FIELD_AP_HOSTAPD, FIELD_AP_MIKROTIK, FIELD_AP_EXTERNAL)
FIELD_NODES = ("n1", "n2")
RE_MAC = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
DEFAULT_WEAK_TXPOWER_MBM = 500
DEFAULT_WEAK_RSSI_DBM = (-85.0, -72.0)
MAX_TXPOWER_MBM = 3000
SSH_KEYS = {"user", "identity_file", "connect_timeout_s", "options"}
PATH_KEYS = {"repo_dir", "hub_repo_dir", "monitoring_state_dir"}
RE_IFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}")


@dataclass(frozen=True)
class FieldEnv:
    ssh_user: str
    identity_file: str
    connect_timeout_s: int
    ssh_options: tuple[str, ...]
    hosts: Mapping[str, str]
    repo_dir: str
    monitoring_state_dir: str
    brokers: Mapping[str, Broker]
    data_dir: str
    wifi_if: str
    panel_internal_url: str
    hub_repo_dir: str
    weak_method: str = WEAK_TXPOWER
    weak_txpower_mbm: int = DEFAULT_WEAK_TXPOWER_MBM
    weak_rssi_dbm: tuple[float, float] = DEFAULT_WEAK_RSSI_DBM
    field_ap: str = FIELD_AP_HOSTAPD
    field_if: str = ""
    node_macs: Mapping[str, str] = field(default_factory=dict)
    node_ips: Mapping[str, str] = field(default_factory=dict)
    field_ip: str = ""
    field_cidr: str = ""
    dhcp_pool: tuple[str, str] = ("", "")
    hub_label: str = HUB_LABEL_DEFAULT
    hub_label_given: bool = False
    hub_power: str = "auto"
    battery_gate: str = "auto"
    battery_min_pct: int = DEFAULT_BATTERY_MIN_PCT
    cpu_governor: str = "auto"
    hub_profile: str = "full"
    hub_profile_given: bool = False

    @property
    def label_folders(self) -> bool:
        return self.lan_ap or self.hub_label_given

    @property
    def power_on(self) -> bool:
        return self.hub_power == "on" or (self.hub_power == "auto" and self.lan_ap)

    @property
    def gate_on(self) -> bool:
        return self.battery_gate == "on" or (self.battery_gate == "auto" and self.hub_label == "laptop")

    @property
    def governor_on(self) -> bool:
        return self.cpu_governor == "on" or (self.cpu_governor == "auto" and self.lan_ap)

    @property
    def profile_on(self) -> bool:
        return self.hub_profile_given

    @property
    def lan_ap(self) -> bool:
        return self.field_ap != FIELD_AP_HOSTAPD

    def node_args(self) -> tuple[str, ...]:
        arguments: list[str] = []
        for node in FIELD_NODES:
            arguments += ["--node", f"{node}={self.node_ips[node]}"]
        return tuple(arguments)

    def host_of(self, vm: str) -> str:
        if vm not in self.hosts:
            raise EnvError(f"unknown machine {vm!r}")
        return self.hosts[vm]

    def missing_broker_secrets(self) -> list[str]:
        missing = []
        for broker in self.brokers.values():
            if broker.user and not broker.password():
                missing.append(f"{broker.name}: no password in {broker.password_file or 'password_file'}")
        return missing


def _weak_settings(data: dict) -> tuple[str, int, tuple[float, float]]:
    method = str(data.get("weak_method", WEAK_TXPOWER))
    if method not in WEAK_METHODS:
        raise EnvError(f"weak_method must be one of {list(WEAK_METHODS)}, got {method!r}")
    mbm = data.get("weak_txpower_mbm", DEFAULT_WEAK_TXPOWER_MBM)
    if isinstance(mbm, bool) or not isinstance(mbm, int) or not 0 < mbm <= MAX_TXPOWER_MBM or mbm % 100:
        raise EnvError(f"weak_txpower_mbm must be a whole dBm in mBm, 100 to {MAX_TXPOWER_MBM} in steps of 100, got {mbm!r}")
    band = data.get("weak_rssi_dbm", list(DEFAULT_WEAK_RSSI_DBM))
    if (not isinstance(band, list) or len(band) != 2 or any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in band)
            or not -127 <= band[0] < band[1] <= 0):
        raise EnvError(f"weak_rssi_dbm must be [low, high] in dBm, -127 <= low < high <= 0, got {band!r}")
    return method, mbm, (float(band[0]), float(band[1]))


def _node_map(data: dict, key: str, check: Any, what: str) -> dict[str, str]:
    raw = data.get(key)
    if not isinstance(raw, dict) or set(raw) != set(FIELD_NODES):
        raise EnvError(f"{key} must map exactly {list(FIELD_NODES)} to {what}")
    values = {}
    for node in FIELD_NODES:
        value = str(raw[node]).strip()
        if not check(value):
            raise EnvError(f"{key}.{node}: {value!r} is not {what}")
        values[node] = value.lower() if key == "node_macs" else value
    if len(set(values.values())) != len(values):
        raise EnvError(f"{key}: the nodes need different values")
    return values


def _is_ipv4(value: str) -> bool:
    try:
        ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return True


def _lan_settings(data: dict, hub_values: Mapping[str, str]) -> dict[str, Any]:
    field_ap = str(data.get("field_ap", FIELD_AP_HOSTAPD))
    if field_ap not in FIELD_APS:
        raise EnvError(f"field_ap must be one of {list(FIELD_APS)}, got {field_ap!r}")
    settings: dict[str, Any] = {"field_ap": field_ap}
    if field_ap == FIELD_AP_HOSTAPD:
        for key in ("field_if", "node_macs", "node_ips"):
            if key in data:
                raise EnvError(f"{key} is for field_ap mikrotik or external, field_ap is hostapd")
        return settings
    field_if = str(data.get("field_if") or "")
    if not RE_IFACE.fullmatch(field_if):
        raise EnvError(f"field_if is required with field_ap {field_ap}, the Ethernet interface of the hub")
    cidr = ipaddress.IPv4Network(hub_values.get("HUB_FIELD_CIDR") or "0.0.0.0/32")
    pool = (hub_values.get("HUB_DHCP_POOL") or "").split()
    macs = _node_map(data, "node_macs", RE_MAC.fullmatch, "a MAC address")
    ips = _node_map(data, "node_ips", _is_ipv4, "an IPv4 address")
    inventory_ips = dict(item.split("=", 1) for item in (hub_values.get("HUB_NODE_IPS") or "").split())
    base = str(cidr.network_address).rsplit(".", 1)[0]
    for node, value in ips.items():
        address = ipaddress.IPv4Address(value)
        if address not in cidr or address in (cidr.network_address, cidr.broadcast_address):
            raise EnvError(f"node_ips.{node}: {value} is outside the field network {cidr}")
        if value in (hub_values.get("HUB_FIELD_IP"), hub_values.get("HUB_FIELD_GATEWAY")):
            raise EnvError(f"node_ips.{node}: {value} belongs to the hub or the gateway")
        if len(pool) == 2 and int(pool[0]) <= int(value.rsplit(".", 1)[1]) <= int(pool[1]):
            raise EnvError(f"node_ips.{node}: {value} is inside the DHCP pool {base}.{pool[0]}-{base}.{pool[1]}, reservations stay outside the pool")
        if inventory_ips.get(node) and inventory_ips[node] != value:
            raise EnvError(f"node_ips.{node}: {value}, but the inventory says {inventory_ips[node]}")
    settings.update(field_if=field_if, node_macs=macs, node_ips=ips, field_ip=hub_values.get("HUB_FIELD_IP", ""), field_cidr=str(cidr),
                    dhcp_pool=(f"{base}.{pool[0]}", f"{base}.{pool[1]}") if len(pool) == 2 else ("", ""))
    return settings


def _hub_settings(data: dict) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    if "hub_label" in data:
        label = str(data["hub_label"])
        if not RE_LABEL.fullmatch(label):
            raise EnvError(f"hub_label must be lower-case letters, digits, '_' or '-', at most 16, got {label!r}")
        settings.update(hub_label=label, hub_label_given=True)
    for key in ("hub_power", "battery_gate", "cpu_governor"):
        if key in data:
            value = data[key]
            value = {True: "on", False: "off"}.get(value, value) if isinstance(value, bool) else str(value)
            if value not in SWITCHES:
                raise EnvError(f"{key} must be one of {list(SWITCHES)}, got {value!r}")
            settings[key] = value
    if "battery_min_pct" in data:
        value = data["battery_min_pct"]
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
            raise EnvError(f"battery_min_pct must be a whole percent from 1 to 100, got {value!r}")
        settings["battery_min_pct"] = value
    if "hub_profile" in data:
        profile = str(data["hub_profile"])
        if profile not in HUB_PROFILES:
            raise EnvError(f"hub_profile must be one of {list(HUB_PROFILES)}, got {profile!r}")
        settings.update(hub_profile=profile, hub_profile_given=True)
    return settings


def build_field_env(data: Any, base_dir: Path = EXPERIMENTS_DIR) -> FieldEnv:
    if not isinstance(data, dict):
        raise EnvError("the environment file must be a YAML mapping")
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise EnvError(f"unknown keys {sorted(unknown)}")
    ssh = _section(data, "ssh", SSH_KEYS)
    paths = _section(data, "paths", PATH_KEYS)
    brokers_raw = _section(data, "brokers", {HUB, CLOUD})
    inventory_path = Path(str(data.get("inventory", "../infra/inventory.yml")))
    if not inventory_path.is_absolute():
        inventory_path = base_dir / inventory_path
    try:
        inventory = inventory_module.load(str(inventory_path))
        cloud = inventory.one(CLOUD)
        monitoring = inventory.one(MONITORING)
        hub_values = inventory_module.export_values(inventory)
    except (inventory_module.InventoryError, OSError, KeyError, ValueError) as error:
        raise EnvError(f"inventory {inventory_path}: {error}") from error
    hub_vpn_ip = hub_values.get("HUB_VPN_IP", "")
    if not hub_vpn_ip:
        raise EnvError("field_hub.vpn_ip is empty in the inventory, Monitoring reaches the hub through the tunnel")
    lan = _lan_settings(data, hub_values)
    wifi_if = str(data.get("wifi_if") or "")
    if lan["field_ap"] == FIELD_AP_HOSTAPD and not RE_IFACE.fullmatch(wifi_if):
        raise EnvError("wifi_if is required, the Wi-Fi interface of the hub")
    if wifi_if and not RE_IFACE.fullmatch(wifi_if):
        raise EnvError("wifi_if is not a valid interface name")
    weak_method, weak_txpower_mbm, weak_rssi_dbm = _weak_settings(data)
    hub_broker = _broker_section(brokers_raw, HUB)
    cloud_broker = _broker_section(brokers_raw, CLOUD)
    return FieldEnv(
        ssh_user=str(ssh.get("user", "agri")),
        identity_file=str(ssh.get("identity_file") or ""),
        connect_timeout_s=int(ssh.get("connect_timeout_s", 10)),
        ssh_options=tuple(str(option) for option in ssh.get("options") or []),
        hosts={HUB: hub_vpn_ip, CLOUD: cloud.mgmt_ip, MONITORING: monitoring.mgmt_ip},
        repo_dir=str(paths.get("repo_dir", "~/agri-iot-v2")),
        monitoring_state_dir=str(paths.get("monitoring_state_dir", "~/agri-iot-v2/experiments/state")),
        brokers={
            HUB: Broker(HUB, hub_vpn_ip, int(hub_values["HUB_MONITOR_PORT"]), False, str(hub_broker.get("user", "monitor")), str(hub_broker.get("password_file") or ""), ""),
            CLOUD: Broker(
                CLOUD,
                cloud.mgmt_ip,
                CLOUD_BROKER_PORT,
                True,
                str(cloud_broker.get("user", "orchestrator")),
                str(cloud_broker.get("password_file") or ""),
                str(cloud_broker.get("ca_file") or ""),
            ),
        },
        data_dir=str(data.get("data_dir", "data")),
        wifi_if=wifi_if,
        panel_internal_url=str(data.get("panel_internal_url") or ""),
        hub_repo_dir=str(paths.get("hub_repo_dir") or paths.get("repo_dir", "~/agri-iot-v2")),
        weak_method=weak_method,
        weak_txpower_mbm=weak_txpower_mbm,
        weak_rssi_dbm=weak_rssi_dbm,
        **lan,
        **_hub_settings(data),
    )


def load_field_env(path: str | Path) -> FieldEnv:
    target = Path(path)
    if not target.exists():
        raise EnvError(f"{target} not found, copy env-field.example.yml to {DEFAULT_ENV_NAME}")
    return build_field_env(yaml.safe_load(target.read_text(encoding="utf-8")) or {}, target.resolve().parent)
