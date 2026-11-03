from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

ARCHS = ("edge", "fog", "cloud")
PROFILES = ("good", "rural", "poor")
PROFILE_ALIASES = {"bad": "poor"}
RUN_STATUSES = ("ok", "invalid", "incomplete", "failed", "interrupted")
FAULTS = ("wan", "hub", "node")
FIELD_MATRICES = {"field-f1": "f1", "field-f2": "f2"}
RQ1 = "rq1_performance"
RQ2 = "rq2_resilience"
RQ3 = "rq3_cost_security"
RQS = (RQ1, RQ2, RQ3)

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_OUT = PACKAGE_DIR / "out"
POWER_MODEL_FILE = PACKAGE_DIR / "power_model.json"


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
    limit_p95_ms: float = 500.0
    limit_loss_pct: float = 1.0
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


def normalise_profile(value: Any) -> str:
    text = str(value).strip().lower()
    return PROFILE_ALIASES.get(text, text)


def primary_broker(arch: str) -> str:
    return "cloud" if arch == "cloud" else "fog"


def vm_role(vm: str) -> str:
    return "edge" if str(vm).startswith("edge") else str(vm)
