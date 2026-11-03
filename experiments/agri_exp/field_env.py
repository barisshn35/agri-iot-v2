from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from agri_infra import inventory as inventory_module

from .envconfig import CLOUD_BROKER_PORT, EXPERIMENTS_DIR, Broker, EnvError, _broker_section, _section

HUB = "hub"
CLOUD = "cloud"
MONITORING = "monitoring"
HUB_BROKER_HOST = "127.0.0.1"
DEFAULT_HUB_FORWARD_PORT = 18830
HUB_BROKER_PORT = 1883
DEFAULT_ENV_NAME = "env-field.yml"
TOP_KEYS = {"inventory", "data_dir", "wifi_if", "hub_ssh_host", "hub_forward_port", "panel_internal_url", "ssh", "paths", "brokers"}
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
    hub_ssh_host: str
    hub_forward_port: int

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
    except (inventory_module.InventoryError, OSError, KeyError, ValueError) as error:
        raise EnvError(f"inventory {inventory_path}: {error}") from error
    wifi_if = str(data.get("wifi_if") or "")
    if not RE_IFACE.fullmatch(wifi_if):
        raise EnvError("wifi_if is required, the Wi-Fi interface of the hub")
    hub_ssh_host = str(data.get("hub_ssh_host") or "")
    if not hub_ssh_host:
        raise EnvError("hub_ssh_host is required, the uplink address of the hub")
    hub_forward_port = int(data.get("hub_forward_port", DEFAULT_HUB_FORWARD_PORT))
    hub_broker = _broker_section(brokers_raw, HUB)
    cloud_broker = _broker_section(brokers_raw, CLOUD)
    return FieldEnv(
        ssh_user=str(ssh.get("user", "agri")),
        identity_file=str(ssh.get("identity_file") or ""),
        connect_timeout_s=int(ssh.get("connect_timeout_s", 10)),
        ssh_options=tuple(str(option) for option in ssh.get("options") or []),
        hosts={HUB: hub_ssh_host, CLOUD: cloud.mgmt_ip, MONITORING: monitoring.mgmt_ip},
        repo_dir=str(paths.get("repo_dir", "~/agri-iot-v2")),
        monitoring_state_dir=str(paths.get("monitoring_state_dir", "~/agri-iot-v2/experiments/state")),
        brokers={
            HUB: Broker(HUB, HUB_BROKER_HOST, hub_forward_port, False, str(hub_broker.get("user", "orchestrator")), str(hub_broker.get("password_file") or ""), ""),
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
        hub_ssh_host=hub_ssh_host,
        hub_forward_port=hub_forward_port,
    )


def load_field_env(path: str | Path) -> FieldEnv:
    target = Path(path)
    if not target.exists():
        raise EnvError(f"{target} not found, copy env-field.example.yml to {DEFAULT_ENV_NAME}")
    return build_field_env(yaml.safe_load(target.read_text(encoding="utf-8")) or {}, target.resolve().parent)
