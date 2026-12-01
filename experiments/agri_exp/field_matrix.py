from __future__ import annotations

import hashlib
import itertools
import json
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from .matrix import ARCHES, MAX_OUTAGE_S, RE_NAME, RE_RUN_ID, MatrixError, Timing, _timing, parse_duration, plan_order, run_seed

TARGET = "field"
FAULTS = ("wan", "hub", "node")
FIELD_PROFILE = "clear"
FIELD_DEVICES = 1
TOP_KEYS = {"name", "target", "description", "seed", "randomize", "defaults", "experiments", "hub_label"}
DEFAULT_KEYS = {"repetitions", "timing"}
EXPERIMENT_KEYS = {"name", "factors", "repetitions", "timing", "description"}
FACTOR_KEYS = {"arch", "tls", "fault", "fault_s", "wifi"}
WIFI_NORMAL = "normal"
WIFI_WEAK = "weak"
WIFI_LEVELS = (WIFI_NORMAL, WIFI_WEAK)
WEAK_TXPOWER = "txpower"
WEAK_PHYSICAL = "physical"
WEAK_METHODS = (WEAK_TXPOWER, WEAK_PHYSICAL)


@dataclass(frozen=True)
class FieldCondition:
    run_id: str
    experiment: str
    rep: int
    seed: int
    arch: str
    tls: bool
    fault: str | None
    fault_s: int
    timing: Timing
    wifi: str = WIFI_NORMAL

    @property
    def base_key(self) -> str:
        return self.run_id.rsplit("-k", 1)[0]

    @property
    def has_fault(self) -> bool:
        return self.fault is not None

    @property
    def weak(self) -> bool:
        return self.wifi == WIFI_WEAK

    def window_s(self) -> float:
        timing = self.timing
        if self.has_fault:
            return timing.outage_at_s + self.fault_s + timing.recovery_s
        return timing.measure_s

    def estimate_s(self) -> float:
        timing = self.timing
        return timing.warmup_s + self.window_s() + timing.drain_s + timing.cooldown_s + timing.overhead_s

    def factors(self) -> dict[str, Any]:
        return {
            "target": TARGET,
            "experiment": self.experiment,
            "rep": self.rep,
            "arch": self.arch,
            "tls": self.tls,
            "fault": self.fault,
            "fault_s": self.fault_s,
            "profile": FIELD_PROFILE,
            "devices": FIELD_DEVICES,
            "outage_s": self.fault_s,
            "store_forward": True,
            "wifi": self.wifi,
        }

    def timing_dict(self) -> dict[str, float]:
        return asdict(self.timing)


@dataclass
class FieldMatrix:
    name: str
    seed: int
    randomize: bool
    conditions: list[FieldCondition]
    warnings: list[str] = field(default_factory=list)
    sha256: str = ""
    hub_label: str | None = None

    def plan(self, weak_method: str = WEAK_TXPOWER) -> list[FieldCondition]:
        if weak_method not in WEAK_METHODS:
            raise MatrixError(f"weak_method must be one of {list(WEAK_METHODS)}")
        normal = plan_order([condition for condition in self.conditions if not condition.weak], self.seed, self.randomize)
        weak = plan_order([condition for condition in self.conditions if condition.weak], self.seed, self.randomize)
        if not weak:
            return normal
        if weak_method == WEAK_PHYSICAL:
            return normal + weak
        ordered: list[FieldCondition] = []
        for rep in sorted({condition.rep for condition in self.conditions}):
            round_items = [condition for condition in normal if condition.rep == rep]
            rng = random.Random(f"{self.seed}:wifi:{rep}")
            for condition in (item for item in weak if item.rep == rep):
                round_items.insert(rng.randint(0, len(round_items)) if self.randomize else len(round_items), condition)
            ordered.extend(round_items)
        return ordered

    def has_weak(self) -> bool:
        return any(condition.weak for condition in self.conditions)

    def estimate_s(self) -> float:
        return sum(condition.estimate_s() for condition in self.conditions)

    def by_run_id(self) -> dict[str, FieldCondition]:
        return {condition.run_id: condition for condition in self.conditions}

    def condition_count(self) -> int:
        return len({condition.base_key for condition in self.conditions})


def make_run_id(experiment: str, arch: str, tls: bool, fault: str | None, fault_s: int, rep: int, wifi: str = WIFI_NORMAL) -> str:
    parts = [experiment, arch, f"tls{int(tls)}"]
    if fault:
        parts += [fault, f"o{fault_s}"]
    if wifi != WIFI_NORMAL:
        parts.append(f"w{wifi}")
    parts.append(f"k{rep:02d}")
    run_id = "-".join(parts)
    if not RE_RUN_ID.fullmatch(run_id):
        raise MatrixError(f"run id {run_id!r} breaks the RUN_ID rule, at most 48 characters")
    return run_id


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _levels(name: str, values: Iterable[Any], allowed: Iterable[Any], what: str) -> list[Any]:
    levels = list(values)
    if not levels:
        raise MatrixError(f"{name}: factor {what} has no levels")
    allowed = list(allowed)
    for level in levels:
        if not any(level is option or (not isinstance(level, bool) and level == option) for option in allowed):
            raise MatrixError(f"{name}: {what} must be one of {allowed}, got {level!r}")
    if len(set(levels)) != len(levels):
        raise MatrixError(f"{name}: factor {what} has duplicate levels")
    return levels


def _fault_seconds(name: str, values: Iterable[Any]) -> list[int]:
    seconds = []
    for value in values:
        parsed = parse_duration(value)
        if parsed != int(parsed) or not 0 < parsed <= MAX_OUTAGE_S:
            raise MatrixError(f"{name}: fault_s must be whole seconds above 0, got {value!r}")
        seconds.append(int(parsed))
    if len(set(seconds)) != len(seconds):
        raise MatrixError(f"{name}: factor fault_s has duplicate levels")
    return seconds


def _build_experiment(experiment: Any, index: int, defaults: dict, base_timing: Timing, seed: int, names: set[str]) -> list[FieldCondition]:
    if not isinstance(experiment, dict):
        raise MatrixError(f"experiments[{index}] must be a mapping")
    name = str(experiment.get("name", ""))
    if not RE_NAME.fullmatch(name):
        raise MatrixError(f"experiments[{index}].name {name!r}: lower-case letters, digits, '_', at most 16")
    if name in names:
        raise MatrixError(f"duplicate experiment name {name!r}")
    names.add(name)
    unknown = set(experiment) - EXPERIMENT_KEYS
    if unknown:
        raise MatrixError(f"{name}: unknown keys {sorted(unknown)}")
    repetitions = experiment.get("repetitions", defaults.get("repetitions", 1))
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or repetitions < 1:
        raise MatrixError(f"{name}: repetitions must be a positive integer")
    factors = experiment.get("factors")
    if not isinstance(factors, dict) or not factors:
        raise MatrixError(f"{name}: factors must be a non-empty mapping")
    unknown = set(factors) - FACTOR_KEYS
    if unknown:
        raise MatrixError(f"{name}: unknown factors {sorted(unknown)}")
    for key in ("arch", "tls"):
        if key not in factors:
            raise MatrixError(f"{name}: factor {key!r} is required")
    arches = _levels(name, _list(factors["arch"]), ARCHES, "arch")
    tls_levels = _levels(name, _list(factors["tls"]), (False, True), "tls")
    if ("fault" in factors) != ("fault_s" in factors):
        raise MatrixError(f"{name}: fault and fault_s go together")
    faults: list[Any] = _levels(name, _list(factors["fault"]), FAULTS, "fault") if "fault" in factors else [None]
    durations = _fault_seconds(name, _list(factors["fault_s"])) if "fault_s" in factors else [0]
    wifi_levels = _levels(name, _list(factors["wifi"]), WIFI_LEVELS, "wifi") if "wifi" in factors else [WIFI_NORMAL]
    if WIFI_WEAK in wifi_levels and "fault" in factors:
        raise MatrixError(f"{name}: weak Wi-Fi runs take no fault")
    timing = _timing(experiment.get("timing"), base_timing)
    conditions = []
    for arch, tls, fault, fault_s, wifi in itertools.product(arches, tls_levels, faults, durations, wifi_levels):
        for rep in range(repetitions):
            run_id = make_run_id(name, arch, tls, fault, fault_s, rep, wifi)
            conditions.append(FieldCondition(run_id, name, rep, run_seed(seed, run_id), arch, tls, fault, fault_s, timing, wifi))
    return conditions


def build_field_matrix(data: Any) -> FieldMatrix:
    if not isinstance(data, dict):
        raise MatrixError("matrix file must be a YAML mapping")
    unknown = set(data) - TOP_KEYS
    if unknown:
        raise MatrixError(f"unknown top-level keys: {sorted(unknown)}")
    if data.get("target") != TARGET:
        raise MatrixError(f"target must be {TARGET!r}")
    seed = data.get("seed", 1)
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise MatrixError("seed must be an integer")
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict) or set(defaults) - DEFAULT_KEYS:
        raise MatrixError(f"defaults may hold only {sorted(DEFAULT_KEYS)}")
    experiments = data.get("experiments")
    if not isinstance(experiments, list) or not experiments:
        raise MatrixError("experiments must be a non-empty list")
    base_timing = _timing(defaults.get("timing"))
    conditions: list[FieldCondition] = []
    names: set[str] = set()
    for index, experiment in enumerate(experiments):
        conditions.extend(_build_experiment(experiment, index, defaults, base_timing, seed, names))
    run_ids = [condition.run_id for condition in conditions]
    if len(set(run_ids)) != len(run_ids):
        raise MatrixError("duplicate run ids")
    randomize = data.get("randomize", True)
    if not isinstance(randomize, bool):
        raise MatrixError("randomize must be true or false")
    hub_label = data.get("hub_label")
    if hub_label is not None and not RE_NAME.fullmatch(str(hub_label)):
        raise MatrixError(f"hub_label {hub_label!r}: lower-case letters, digits, '_', at most 16")
    return FieldMatrix(str(data.get("name", "field")), seed, randomize, conditions, hub_label=None if hub_label is None else str(hub_label))


def load_field_matrix(path: str | Path) -> FieldMatrix:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    matrix = build_field_matrix(data)
    matrix.sha256 = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    return matrix


def is_field_matrix(path: str | Path) -> bool:
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return False
    return isinstance(data, dict) and data.get("target") == TARGET
