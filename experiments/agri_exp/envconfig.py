from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from agri_common.config import MqttSettings
from agri_infra import inventory as inventory_module

EXPERIMENTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = EXPERIMENTS_DIR.parent
PLACEMENT_TABLE = REPO_ROOT / "infra" / "compose" / "placement.tsv"
SYNC_TABLE_NAME = "placement-sync.tsv"
PROFILES_CONF = REPO_ROOT / "router" / "profiles.conf"
CLOUD_BROKER_PORT = 8883
TOP_KEYS = {"inventory", "data_dir", "state_dir", "textfile_dir", "panel_internal_url", "ssh", "paths", "brokers", "prometheus"}
SSH_KEYS = {"user", "identity_file", "connect_timeout_s", "options"}
PATH_KEYS = {"repo_dir", "router_dir", "labels_csv"}
BROKER_KEYS = {"user", "password_file", "ca_file"}
PROMETHEUS_KEYS = {"url", "step_s"}
MONITORING = "monitoring"


class EnvError(ValueError):
    pass


@dataclass(frozen=True)
class Broker:
    name: str
    host: str
    port: int
    tls: bool
    user: str
    password_file: str
    ca_file: str

    def password(self) -> str:
        if not self.password_file:
            return ""
        path = Path(os.path.expanduser(self.password_file))
        if not path.is_file():
            return ""
        lines = path.read_text(encoding="utf-8").splitlines()
        return lines[0].strip() if lines else ""

    def settings(self) -> MqttSettings:
        return MqttSettings(
            host=self.host,
            port=self.port,
            user=self.user or None,
            password=self.password() or None,
            tls=self.tls,
            ca_file=os.path.expanduser(self.ca_file) if self.ca_file else None,
            client_id=f"orchestrator-{self.name}",
            clean_session=False,
        )


@dataclass(frozen=True)
class Env:
    ssh_user: str
    identity_file: str
    connect_timeout_s: int
    ssh_options: tuple[str, ...]
    hosts: Mapping[str, str]
    edges: tuple[str, ...]
    repo_dir: str
    router_dir: str
    labels_csv: str
    brokers: Mapping[str, Broker]
    prometheus_url: str
    prometheus_step_s: float
    data_dir: str
    state_dir: str = "state"
    textfile_dir: str = ""
    panel_internal_url: str = ""
    placement_table: Path = PLACEMENT_TABLE
    profiles_conf: Path = PROFILES_CONF

    @property
    def sync_table(self) -> Path:
        return Path(self.placement_table).with_name(SYNC_TABLE_NAME)

    def state_path(self) -> Path:
        path = Path(self.state_dir)
        return path if path.is_absolute() else EXPERIMENTS_DIR / path

    def host_of(self, vm: str) -> str:
        if vm not in self.hosts:
            raise EnvError(f"unknown VM {vm!r}")
        return self.hosts[vm]

    def role_of(self, vm: str) -> str:
        return "edge" if vm in self.edges else vm

    def stack_vms(self) -> list[str]:
        return ["cloud", "fog", *self.edges]

    def clock_vms(self) -> list[str]:
        return [*self.stack_vms(), "router", MONITORING]

    def missing_broker_secrets(self) -> list[str]:
        missing = []
        for broker in self.brokers.values():
            if broker.user and not broker.password():
                missing.append(f"{broker.name}: no password in {broker.password_file or 'password_file'}")
        return missing


def _section(data: Mapping[str, Any], key: str, allowed: set[str]) -> dict[str, Any]:
    section = data.get(key) or {}
    if not isinstance(section, dict):
        raise EnvError(f"{key} must be a mapping")
    unknown = set(section) - allowed
    if unknown:
        raise EnvError(f"{key}: unknown keys {sorted(unknown)}")
    return section


def _broker_section(brokers: Mapping[str, Any], name: str) -> dict[str, Any]:
    section = brokers.get(name) or {}
    if not isinstance(section, dict):
        raise EnvError(f"brokers.{name} must be a mapping")
    if "password" in section:
        raise EnvError(f"brokers.{name}: use password_file, the password does not belong in this file")
    unknown = set(section) - BROKER_KEYS
    if unknown:
        raise EnvError(f"brokers.{name}: unknown keys {sorted(unknown)}")
    return section


def build_env(data: Any, base_dir: Path = EXPERIMENTS_DIR) -> Env:
    if not isinstance(data, dict):
        raise EnvError("the environment file must be a YAML mapping")
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise EnvError(f"unknown keys {sorted(unknown)}")
    ssh = _section(data, "ssh", SSH_KEYS)
    paths = _section(data, "paths", PATH_KEYS)
    prometheus = _section(data, "prometheus", PROMETHEUS_KEYS)
    brokers_raw = _section(data, "brokers", {"fog", "cloud"})
    inventory_path = Path(str(data.get("inventory", "../infra/inventory.yml")))
    if not inventory_path.is_absolute():
        inventory_path = base_dir / inventory_path
    try:
        inventory = inventory_module.load(str(inventory_path))
        edges = inventory.edges()
        fog = inventory.one("fog")
        cloud = inventory.one("cloud")
        router = inventory.one("router")
        monitoring = inventory.one(MONITORING)
        fog_port = int(inventory.raw["fog_monitor_listener_port"])
    except (inventory_module.InventoryError, OSError, KeyError, ValueError) as error:
        raise EnvError(f"inventory {inventory_path}: {error}") from error
    if not edges:
        raise EnvError(f"inventory {inventory_path}: no Edge VM")
    hosts = {host.name: host.mgmt_ip for host in edges}
    hosts.update({"cloud": cloud.mgmt_ip, "fog": fog.mgmt_ip, "router": router.mgmt_ip, MONITORING: monitoring.mgmt_ip})
    fog_broker = _broker_section(brokers_raw, "fog")
    cloud_broker = _broker_section(brokers_raw, "cloud")
    return Env(
        ssh_user=str(ssh.get("user", "agri")),
        identity_file=str(ssh.get("identity_file") or ""),
        connect_timeout_s=int(ssh.get("connect_timeout_s", 10)),
        ssh_options=tuple(str(option) for option in ssh.get("options") or []),
        hosts=hosts,
        edges=tuple(host.name for host in edges),
        repo_dir=str(paths.get("repo_dir", "~/agri-iot-v2")),
        router_dir=str(paths.get("router_dir", "/opt/agri-router")),
        labels_csv=str(paths.get("labels_csv", "/var/lib/agri-iot/vsensors/labels.csv")),
        brokers={
            "fog": Broker(
                "fog",
                fog.mgmt_ip,
                fog_port,
                False,
                str(fog_broker.get("user", "orchestrator")),
                str(fog_broker.get("password_file") or ""),
                "",
            ),
            "cloud": Broker(
                "cloud",
                cloud.mgmt_ip,
                CLOUD_BROKER_PORT,
                True,
                str(cloud_broker.get("user", "orchestrator")),
                str(cloud_broker.get("password_file") or ""),
                str(cloud_broker.get("ca_file") or ""),
            ),
        },
        prometheus_url=str(prometheus.get("url", "http://127.0.0.1:9090")).rstrip("/"),
        prometheus_step_s=float(prometheus.get("step_s", 10)),
        data_dir=str(data.get("data_dir", "data")),
        state_dir=str(data.get("state_dir") or "state"),
        textfile_dir=str(data.get("textfile_dir") or ""),
        panel_internal_url=str(data.get("panel_internal_url") or ""),
    )


def load_env(path: str | Path) -> Env:
    target = Path(path)
    if not target.exists():
        raise EnvError(f"{target} not found, copy env.example.yml to env.yml")
    return build_env(yaml.safe_load(target.read_text(encoding="utf-8")) or {}, target.resolve().parent)
