from __future__ import annotations

import hashlib
import itertools
import json
import random
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

ARCHES = ("edge", "fog", "cloud")
PROFILES = ("good", "rural", "poor")
PROFILE_ALIASES = {"bad": "poor"}
OUTAGE_MODES = ("link", "loss")
FACTORS = ("arch", "profile", "devices", "interval_s", "outage_s", "store_forward", "sync", "anomaly_mode")
REQUIRED_FACTORS = ("arch", "profile", "devices", "interval_s")
FACTOR_DEFAULTS: dict[str, Any] = {"outage_s": 0, "store_forward": True, "sync": False, "anomaly_mode": "thread"}
ANOMALY_MODES = ("thread", "process")
TIMING_DEFAULTS = {
    "warmup_s": 60.0,
    "measure_s": 600.0,
    "outage_at_s": 60.0,
    "recovery_s": 300.0,
    "drain_s": 10.0,
    "cooldown_s": 5.0,
    "overhead_s": 90.0,
}
RE_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,47}")
RE_NAME = re.compile(r"[a-z0-9][a-z0-9_]{0,15}")
MAX_OUTAGE_S = 86400
DEFAULT_TIME_SCALE = 60.0


class MatrixError(ValueError):
    pass


@dataclass(frozen=True)
class Timing:
    warmup_s: float
    measure_s: float
    outage_at_s: float
    recovery_s: float
    drain_s: float
    cooldown_s: float
    overhead_s: float


@dataclass(frozen=True)
class Condition:
    run_id: str
    experiment: str
    rep: int
    seed: int
    arch: str
    profile: str
    devices: int
    interval_s: float
    outage_s: int
    store_forward: bool
    anomaly_rate: float
    time_scale: float
    outage_mode: str
    timing: Timing
    sync: bool = False
    anomaly_mode: str = "thread"

    @property
    def base_key(self) -> str:
        return self.run_id.rsplit("-k", 1)[0]

    @property
    def has_outage(self) -> bool:
        return self.outage_s > 0

    def window_s(self) -> float:
        timing = self.timing
        if self.has_outage:
            return timing.outage_at_s + self.outage_s + timing.recovery_s
        return timing.measure_s

    def estimate_s(self) -> float:
        timing = self.timing
        return timing.warmup_s + self.window_s() + timing.drain_s + timing.cooldown_s + timing.overhead_s

    def factors(self) -> dict[str, Any]:
        return {
            "experiment": self.experiment,
            "rep": self.rep,
            "arch": self.arch,
            "profile": self.profile,
            "devices": self.devices,
            "interval_s": self.interval_s,
            "outage_s": self.outage_s,
            "store_forward": self.store_forward,
            "sync": self.sync,
            "anomaly_mode": self.anomaly_mode,
            "anomaly_rate": self.anomaly_rate,
            "time_scale": self.time_scale,
            "outage_mode": self.outage_mode if self.has_outage else None,
        }

    def timing_dict(self) -> dict[str, float]:
        return asdict(self.timing)


@dataclass
class Matrix:
    name: str
    seed: int
    randomize: bool
    conditions: list[Condition]
    warnings: list[str] = field(default_factory=list)
    sha256: str = ""

    def plan(self) -> list[Condition]:
        return plan_order(self.conditions, self.seed, self.randomize)

    def estimate_s(self) -> float:
        return sum(condition.estimate_s() for condition in self.conditions)

    def by_run_id(self) -> dict[str, Condition]:
        return {condition.run_id: condition for condition in self.conditions}

    def condition_count(self) -> int:
        return len({condition.base_key for condition in self.conditions})


def parse_duration(value: Any) -> float:
    if isinstance(value, bool):
        raise MatrixError(f"bad duration: {value!r}")
    if isinstance(value, (int, float)):
        if value < 0:
            raise MatrixError(f"negative duration: {value!r}")
        return float(value)
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(s|m|h|min)?\s*", str(value))
    if not match:
        raise MatrixError(f"bad duration: {value!r}, use 30, 30s, 2m, 10m")
    return float(match.group(1)) * {"s": 1, None: 1, "m": 60, "min": 60, "h": 3600}[match.group(2)]


def normalise_profile(value: Any) -> str:
    text = str(value).strip().lower()
    text = PROFILE_ALIASES.get(text, text)
    if text not in PROFILES:
        raise MatrixError(f"unknown network profile {value!r}")
    return text


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    raise MatrixError(f"expected true or false, got {value!r}")


def _normalise_factor(key: str, value: Any) -> Any:
    if key == "arch":
        text = str(value).strip().lower()
        if text not in ARCHES:
            raise MatrixError(f"arch must be one of {ARCHES}, got {value!r}")
        return text
    if key == "profile":
        return normalise_profile(value)
    if key == "devices":
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise MatrixError(f"devices must be a positive integer, got {value!r}")
        return value
    if key == "interval_s":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 5:
            raise MatrixError(f"interval_s must be between 1 and 5, got {value!r}")
        return float(value)
    if key == "outage_s":
        seconds = parse_duration(value)
        if seconds != int(seconds) or seconds > MAX_OUTAGE_S:
            raise MatrixError(f"outage_s must be whole seconds up to {MAX_OUTAGE_S}, got {value!r}")
        return int(seconds)
    if key in ("store_forward", "sync"):
        return _as_bool(value)
    if key == "anomaly_mode":
        if value not in ANOMALY_MODES:
            raise MatrixError(f"anomaly_mode must be one of {ANOMALY_MODES}, got {value!r}")
        return value
    raise MatrixError(f"unknown factor {key!r}, allowed: {', '.join(FACTORS)}")


def _timing(raw: Mapping[str, Any] | None, base: Timing | None = None) -> Timing:
    values = asdict(base) if base else dict(TIMING_DEFAULTS)
    for key, value in (raw or {}).items():
        if key not in TIMING_DEFAULTS:
            raise MatrixError(f"unknown timing key {key!r}")
        values[key] = parse_duration(value)
    if values["measure_s"] <= 0:
        raise MatrixError("measure_s must be above 0")
    return Timing(**values)


def _token(value: float) -> str:
    return f"{value:g}".replace(".", "p")


def make_run_id(experiment: str, factors: Mapping[str, Any], rep: int) -> str:
    parts = [experiment, factors["arch"], factors["profile"], f"n{factors['devices']}", f"i{_token(factors['interval_s'])}"]
    if factors["outage_s"] > 0:
        parts.append(f"o{factors['outage_s']}")
    if factors["outage_s"] > 0 or not factors["store_forward"]:
        parts.append("sf1" if factors["store_forward"] else "sf0")
    if factors.get("sync"):
        parts.append("sy1")
    if factors.get("anomaly_mode", "thread") == "process":
        parts.append("ap1")
    parts.append(f"k{rep:02d}")
    run_id = "-".join(parts)
    if not RE_RUN_ID.fullmatch(run_id):
        raise MatrixError(f"run id {run_id!r} breaks the RUN_ID rule, at most 48 characters")
    return run_id


def run_seed(matrix_seed: int, run_id: str) -> int:
    digest = hashlib.sha256(f"{matrix_seed}:{run_id}".encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _anomaly_rate(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1:
        raise MatrixError(f"anomaly_rate must be in [0, 1), got {value!r}")
    return float(value)


def _time_scale(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise MatrixError(f"time_scale must be above 0, got {value!r}")
    return float(value)


def _levels(name: str, factors: Mapping[str, Any], skip: Iterable[str] = ()) -> dict[str, list[Any]]:
    levels: dict[str, list[Any]] = {}
    for key in FACTORS:
        if key in skip:
            continue
        raw = factors.get(key, FACTOR_DEFAULTS.get(key))
        raw = raw if isinstance(raw, list) else [raw]
        if not raw:
            raise MatrixError(f"{name}: factor {key!r} has no levels")
        values = [_normalise_factor(key, value) for value in raw]
        if len(set(values)) != len(values):
            raise MatrixError(f"{name}: factor {key!r} has duplicate levels")
        levels[key] = values
    return levels


def _build_experiment(experiment, index, defaults, base_timing, seed, names, warnings) -> list[Condition]:
    if not isinstance(experiment, dict):
        raise MatrixError(f"experiments[{index}] must be a mapping")
    name = str(experiment.get("name", ""))
    if not RE_NAME.fullmatch(name):
        raise MatrixError(f"experiments[{index}].name {name!r}: lower-case letters, digits, '_', at most 16")
    names.add(name)
    unknown = set(experiment) - {"name", "factors", "points", "repetitions", "timing", "anomaly_rate", "time_scale", "outage_mode", "description"}
    if unknown:
        raise MatrixError(f"{name}: unknown keys {sorted(unknown)}")
    repetitions = experiment.get("repetitions", defaults.get("repetitions", 1))
    if isinstance(repetitions, bool) or not isinstance(repetitions, int) or repetitions < 1:
        raise MatrixError(f"{name}: repetitions must be a positive integer")
    mode = str(experiment.get("outage_mode", defaults.get("outage_mode", "link")))
    if mode not in OUTAGE_MODES:
        raise MatrixError(f"{name}: outage_mode must be one of {OUTAGE_MODES}")
    rate = _anomaly_rate(experiment.get("anomaly_rate", defaults.get("anomaly_rate", 0)))
    time_scale = _time_scale(experiment.get("time_scale", defaults.get("time_scale", DEFAULT_TIME_SCALE)))
    timing = _timing(experiment.get("timing"), base_timing)
    factors = experiment.get("factors")
    if not isinstance(factors, dict) or not factors:
        raise MatrixError(f"{name}: factors must be a non-empty mapping")
    for key in factors:
        if key not in FACTORS:
            raise MatrixError(f"{name}: unknown factor {key!r}")
    points = _points(name, experiment.get("points"), factors)
    point_keys = set(points[0])
    for key in REQUIRED_FACTORS:
        if key not in factors and key not in point_keys:
            raise MatrixError(f"{name}: factor {key!r} is required")
    levels = _levels(name, factors, point_keys)
    if len(levels.get("store_forward", [])) > 1 and not any(level > 0 for level in levels.get("outage_s", [0])):
        warnings.append(f"{name}: store_forward varies without an outage, the factor has no effect")
    free = [key for key in FACTORS if key not in point_keys]
    combinations = []
    for combination in itertools.product(*(levels[key] for key in free)):
        for point in points:
            merged = {**dict(zip(free, combination)), **point}
            combinations.append({key: merged[key] for key in FACTORS})
    conditions = []
    for chosen in combinations:
        for rep in range(repetitions):
            run_id = make_run_id(name, chosen, rep)
            conditions.append(
                Condition(
                    run_id=run_id,
                    experiment=name,
                    rep=rep,
                    seed=run_seed(seed, run_id),
                    anomaly_rate=rate,
                    time_scale=time_scale,
                    outage_mode=mode,
                    timing=timing,
                    **chosen,
                )
            )
    return conditions


def _points(name: str, raw: Any, factors: Mapping[str, Any]) -> list[dict[str, Any]]:
    if raw is None:
        return [{}]
    if not isinstance(raw, list) or not raw or not all(isinstance(point, dict) and point for point in raw):
        raise MatrixError(f"{name}: points must be a non-empty list of mappings")
    keys = set(raw[0])
    for point in raw:
        if set(point) != keys:
            raise MatrixError(f"{name}: every point must name the same factors")
    for key in sorted(keys):
        if key not in FACTORS:
            raise MatrixError(f"{name}: unknown factor {key!r} in points")
        if key in factors:
            raise MatrixError(f"{name}: factor {key!r} is given in factors and in points")
    points = [{key: _normalise_factor(key, point[key]) for key in sorted(keys)} for point in raw]
    if len({tuple(point.items()) for point in points}) != len(points):
        raise MatrixError(f"{name}: duplicate points")
    return points


def build_matrix(data: Any) -> Matrix:
    if not isinstance(data, dict):
        raise MatrixError("matrix file must be a YAML mapping")
    unknown = set(data) - {"name", "seed", "randomize", "defaults", "experiments", "description"}
    if unknown:
        raise MatrixError(f"unknown top-level keys: {sorted(unknown)}")
    seed = data.get("seed", 1)
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise MatrixError("seed must be an integer")
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise MatrixError("defaults must be a mapping")
    unknown = set(defaults) - {"repetitions", "anomaly_rate", "time_scale", "timing", "outage_mode"}
    if unknown:
        raise MatrixError(f"unknown defaults: {sorted(unknown)}")
    experiments = data.get("experiments")
    if not isinstance(experiments, list) or not experiments:
        raise MatrixError("experiments must be a non-empty list")
    base_timing = _timing(defaults.get("timing"))
    conditions: list[Condition] = []
    warnings: list[str] = []
    names: set[str] = set()
    for index, experiment in enumerate(experiments):
        conditions.extend(_build_experiment(experiment, index, defaults, base_timing, seed, names, warnings))
    run_ids = [condition.run_id for condition in conditions]
    if len(set(run_ids)) != len(run_ids):
        raise MatrixError("duplicate run ids")
    return Matrix(str(data.get("name", "matrix")), seed, _as_bool(data.get("randomize", True)), conditions, warnings)


def load_matrix(path: str | Path) -> Matrix:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    matrix = build_matrix(data)
    matrix.sha256 = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    return matrix


def plan_order(conditions: Iterable[Condition], seed: int, randomize: bool = True) -> list[Condition]:
    rounds: dict[int, list[Condition]] = {}
    for condition in conditions:
        rounds.setdefault(condition.rep, []).append(condition)
    ordered: list[Condition] = []
    for rep in sorted(rounds):
        items = sorted(rounds[rep], key=lambda condition: condition.run_id)
        if randomize:
            random.Random(f"{seed}:round:{rep}").shuffle(items)
        ordered.extend(items)
    return ordered


def format_duration(seconds: float) -> str:
    total = int(round(seconds))
    days, total = divmod(total, 86400)
    hours, total = divmod(total, 3600)
    minutes, total = divmod(total, 60)
    parts = []
    if days:
        parts.append(f"{days} d")
    if hours or days:
        parts.append(f"{hours} h")
    parts.append(f"{minutes} min")
    if total and not days:
        parts.append(f"{total} s")
    return " ".join(parts)


def summary_lines(matrix: Matrix, conditions: list[Condition]) -> list[str]:
    families: dict[str, list[Condition]] = {}
    for condition in conditions:
        families.setdefault(condition.experiment, []).append(condition)
    lines = [f"matrix: {matrix.name}, seed {matrix.seed}, order {'random' if matrix.randomize else 'fixed'}"]
    for name, members in families.items():
        estimate = sum(member.estimate_s() for member in members)
        lines.append(
            f"  {name}: {len({member.base_key for member in members})} conditions, {len(members)} runs, "
            f"{format_duration(estimate)}"
        )
    total = sum(condition.estimate_s() for condition in conditions)
    lines.append(f"conditions: {len({condition.base_key for condition in conditions})}")
    lines.append(f"runs: {len(conditions)}")
    lines.append(f"estimated_total_s: {int(round(total))}")
    lines.append(f"estimated_total: {format_duration(total)}")
    return lines
