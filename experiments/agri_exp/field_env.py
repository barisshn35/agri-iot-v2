from __future__ import annotations

import re
from dataclasses import dataclass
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
TOP_KEYS = {"inventory", "data_dir", "wifi_if", "panel_internal_url", "ssh", "paths", "brokers", "weak_method", "weak_txpower_mbm", "weak_rssi_dbm"}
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
    wifi_if = str(data.get("wifi_if") or "")
    if not RE_IFACE.fullmatch(wifi_if):
        raise EnvError("wifi_if is required, the Wi-Fi interface of the hub")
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
    )


def load_field_env(path: str | Path) -> FieldEnv:
    target = Path(path)
    if not target.exists():
        raise EnvError(f"{target} not found, copy env-field.example.yml to {DEFAULT_ENV_NAME}")
    return build_field_env(yaml.safe_load(target.read_text(encoding="utf-8")) or {}, target.resolve().parent)
