from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

ARCHS = ("edge", "fog", "cloud")
PROFILES = ("good", "rural", "poor")
PROFILE_ALIASES = {"bad": "poor"}
RUN_STATUSES = ("ok", "invalid", "incomplete", "failed", "interrupted")
FAULTS = ("wan", "hub", "node")
FIELD_MATRICES = {"field-f1": "f1", "field-f2": "f2", "field-laptop-energy": "f1"}
MAIN_HUB = ("desktop", "full")
RQ1 = "rq1_performance"
RQ2 = "rq2_resilience"
RQ3 = "rq3_cost_security"
RQS = (RQ1, RQ2, RQ3)

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_OUT = PACKAGE_DIR / "out"
POWER_MODEL_FILE = PACKAGE_DIR / "power_model.json"
PLACEMENT_FILE = PACKAGE_DIR.parent / "infra" / "compose" / "placement.tsv"
ARCHITECTURE_SERVICES = frozenset({"decision", "mosquitto", "gateway"})
LIMITS_FILE = PACKAGE_DIR / "scalability_limits.json"
PRIMARY_LIMIT = "primary"


@dataclass(frozen=True)
class Params:
    seed: int = 20261016
    ci: float = 0.95
    n_boot: int = 2000
    boot_max_n: int = 20000
    alpha: float = 0.05
    clip_tol_ms: float = 1.0
    min_n_p99: int = 100
    min_n_run_p95: int = 20
    perm_exact_limit: int = 100000
    perm_monte_carlo: int = 20000
    ref_devices: int = 100
    ref_interval_s: float = 5.0
    ref_profile: str = "rural"
    max_gap_factor: float = 5.0
    langs: tuple[str, ...] = ("en", "tr")
    formats: tuple[str, ...] = ("png", "svg")
    dpi: int = 200

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["langs"] = list(self.langs)
        data["formats"] = list(self.formats)
        return data


def update_params(params: Params, changes: dict[str, Any]) -> Params:
    known = {item.name for item in fields(Params)}
    unknown = sorted(set(changes) - known)
    if unknown:
        raise ValueError("unknown parameters: " + ", ".join(unknown))
    prepared = dict(changes)
    for key in ("langs", "formats"):
        if key in prepared:
            prepared[key] = tuple(prepared[key])
    return replace(params, **prepared)


@dataclass(frozen=True)
class PowerModel:
    idle_w_per_vcpu: float
    max_w_per_vcpu: float
    vm_vcpus: dict[str, int]
    roles_included: tuple[str, ...]
    roles_separate: tuple[str, ...]
    sha256: str

    def watts(self, role: str, cpu_pct: float) -> float:
        span = self.max_w_per_vcpu - self.idle_w_per_vcpu
        return self.vm_vcpus[role] * (self.idle_w_per_vcpu + span * cpu_pct / 100.0)

    def idle_watts(self, role: str) -> float:
        return self.vm_vcpus[role] * self.idle_w_per_vcpu

    def core_watts(self, cores: float) -> float:
        return (self.max_w_per_vcpu - self.idle_w_per_vcpu) * cores

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": "analysis/power_model.json",
            "sha256": self.sha256,
            "idle_w_per_vcpu": self.idle_w_per_vcpu,
            "max_w_per_vcpu": self.max_w_per_vcpu,
            "vm_vcpus": dict(self.vm_vcpus),
            "roles_included": list(self.roles_included),
            "roles_separate": list(self.roles_separate),
        }


@dataclass(frozen=True)
class PlacementTable:
    services: dict[str, dict[str, frozenset[str]]]
    sha256: str

    def runs_architecture_service(self, arch: str, role: str) -> bool:
        return bool(self.services[arch].get(role, frozenset()) & ARCHITECTURE_SERVICES)

    def to_dict(self) -> dict[str, Any]:
        return {"file": "infra/compose/placement.tsv", "sha256": self.sha256}


def load_placement_table(path: Path = PLACEMENT_FILE) -> PlacementTable:
    raw = Path(path).read_bytes().replace(b"\r\n", b"\n")
    services: dict[str, dict[str, frozenset[str]]] = {}
    for line in raw.decode("utf-8").splitlines():
        placement, vm, names = line.split("\t")
        services.setdefault(placement, {})[vm] = frozenset(names.split())
    missing = sorted(set(ARCHS) - set(services))
    if missing:
        raise ValueError(f"{path}: no rows for " + ", ".join(missing))
    return PlacementTable(services, hashlib.sha256(raw).hexdigest())


def load_power_model(path: Path = POWER_MODEL_FILE) -> PowerModel:
    raw = Path(path).read_bytes().replace(b"\r\n", b"\n")
    data = json.loads(raw.decode("utf-8"))
    idle, full = float(data["idle_w_per_vcpu"]), float(data["max_w_per_vcpu"])
    if not 0 <= idle <= full:
        raise ValueError(f"{path}: need 0 <= idle_w_per_vcpu <= max_w_per_vcpu")
    included = tuple(str(role) for role in data["roles_included"])
    separate = tuple(str(role) for role in data["roles_separate"])
    if set(included) & set(separate):
        raise ValueError(f"{path}: a role cannot be both in the total and separate")
    vcpus = {str(role): int(count) for role, count in data["vm_vcpus"].items()}
    missing = sorted(set(included + separate) - set(vcpus))
    if missing:
        raise ValueError(f"{path}: no vCPU count for " + ", ".join(missing))
    return PowerModel(idle, full, vcpus, included, separate, hashlib.sha256(raw).hexdigest())


@dataclass(frozen=True)
class ScalabilityLimit:
    name: str
    label: dict[str, str]
    p95_ms: float
    loss_pct: float

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "label": dict(self.label), "p95_ms": self.p95_ms, "loss_pct": self.loss_pct}


@dataclass(frozen=True)
class ScalabilityLimits:
    items: tuple[ScalabilityLimit, ...]
    file: str
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {"file": self.file, "sha256": self.sha256, "limits": [item.to_dict() for item in self.items]}


def _limit_number(raw: dict[str, Any], key: str, where: str, minimum_excluded: bool) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{where}: {key} must be a finite number")
    if value < 0 or (minimum_excluded and value == 0):
        raise ValueError(f"{where}: {key} must be {'above' if minimum_excluded else 'at least'} 0")
    return float(value)


def _parse_limit(raw: Any, where: str) -> ScalabilityLimit:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: must be an object")
    unknown = sorted(set(raw) - {"name", "label", "p95_ms", "loss_pct"})
    if unknown:
        raise ValueError(f"{where}: unknown keys: " + ", ".join(unknown))
    name = raw.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_]{1,24}", name):
        raise ValueError(f"{where}: name must match [a-z0-9_]{{1,24}}")
    label = raw.get("label")
    if not isinstance(label, dict) or set(label) != {"en", "tr"} or not all(isinstance(text, str) and text for text in label.values()):
        raise ValueError(f"{where}: label must hold non-empty en and tr")
    return ScalabilityLimit(name, {"en": label["en"], "tr": label["tr"]}, _limit_number(raw, "p95_ms", where, True), _limit_number(raw, "loss_pct", where, False))


def load_scalability_limits(path: Path = LIMITS_FILE) -> ScalabilityLimits:
    path = Path(path)
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as error:
        raise ValueError(f"{path}: not valid JSON: {error}") from error
    entries = data.get("limits") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{path}: limits must be a non-empty list")
    items = tuple(_parse_limit(entry, f"{path}: limits[{index}]") for index, entry in enumerate(entries))
    names = [item.name for item in items]
    if len(set(names)) != len(names):
        raise ValueError(f"{path}: limit names must be unique")
    if PRIMARY_LIMIT not in names:
        raise ValueError(f"{path}: a limit named {PRIMARY_LIMIT} is required")
    shown = "analysis/" + path.name if path.resolve() == LIMITS_FILE.resolve() else path.name
    return ScalabilityLimits(items, shown, hashlib.sha256(raw).hexdigest())


def normalise_profile(value: Any) -> str:
    text = str(value).strip().lower()
    return PROFILE_ALIASES.get(text, text)


def primary_broker(arch: str) -> str:
    return "cloud" if arch == "cloud" else "fog"


def vm_role(vm: str) -> str:
    return "edge" if str(vm).startswith("edge") else str(vm)
