from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from itertools import combinations
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy import stats as sps

QUANTILES = (0.5, 0.95, 0.99)
TIE_TOLERANCE = 1e-9
DUNN_COLUMNS = ["group_a", "group_b", "n_a", "n_b", "mean_rank_a", "mean_rank_b", "z", "p", "p_adj"]


def rng_for(seed: int, *key: Any) -> np.random.Generator:
    digest = hashlib.sha256(repr((int(seed),) + tuple(str(item) for item in key)).encode()).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "little"))


def clean(values: Any) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    return array[np.isfinite(array)]


def percentiles(values: Any, quantiles: Sequence[float] = QUANTILES) -> np.ndarray:
    array = clean(values)
    if array.size == 0:
        return np.full(len(quantiles), np.nan)
    return np.quantile(array, quantiles, method="linear")


def _order_stat_ci(ordered: np.ndarray, quantile: float, ci: float) -> tuple[float, float]:
    size = ordered.size
    half = sps.norm.ppf(0.5 + ci / 2) * math.sqrt(size * quantile * (1 - quantile))
    low = int(max(0, math.floor(size * quantile - half) - 1))
    high = int(min(size - 1, math.ceil(size * quantile + half)))
    return float(ordered[low]), float(ordered[high])


def bootstrap_ci(values: Any, *, seed: int, key: Sequence[Any] = (), ci: float = 0.95, n_boot: int = 2000,
                 max_n: int = 20000, quantiles: Sequence[float] = QUANTILES) -> dict[str, Any]:
    array = clean(values)
    size = array.size
    names = [f"p{int(round(q * 100))}" for q in quantiles]
    all_names = ["mean", *names]
    result: dict[str, Any] = {"n": int(size)}
    if size == 0:
        for name in all_names:
            result[name] = result[f"{name}_lo"] = result[f"{name}_hi"] = np.nan
        result["ci_method"] = "none"
        return result
    point = np.concatenate([[array.mean()], np.quantile(array, quantiles, method="linear")])
    for name, value in zip(all_names, point):
        result[name] = float(value)
    if size == 1:
        for name in all_names:
            result[f"{name}_lo"] = result[f"{name}_hi"] = np.nan
        result["ci_method"] = "none"
        return result
    alpha = (1 - ci) / 2
    if size <= max_n:
        rng = rng_for(seed, "boot", *key)
        boot = np.empty((n_boot, len(all_names)))
        chunk = max(1, int(2_000_000 // size))
        for start in range(0, n_boot, chunk):
            count = min(chunk, n_boot - start)
            sample = array[rng.integers(0, size, size=(count, size))]
            boot[start:start + count, 0] = sample.mean(axis=1)
            boot[start:start + count, 1:] = np.quantile(sample, quantiles, axis=1, method="linear").T
        lows = np.quantile(boot, alpha, axis=0)
        highs = np.quantile(boot, 1 - alpha, axis=0)
        for index, name in enumerate(all_names):
            result[f"{name}_lo"], result[f"{name}_hi"] = float(lows[index]), float(highs[index])
        result["ci_method"] = f"bootstrap({n_boot})"
        return result
    ordered = np.sort(array)
    margin = sps.t.ppf(1 - alpha, size - 1) * array.std(ddof=1) / math.sqrt(size)
    result["mean_lo"], result["mean_hi"] = float(array.mean() - margin), float(array.mean() + margin)
    for quantile, name in zip(quantiles, names):
        result[f"{name}_lo"], result[f"{name}_hi"] = _order_stat_ci(ordered, quantile, ci)
    result["ci_method"] = "order-statistic"
    return result


def bootstrap_mean_ci(values: Any, *, seed: int, key: Sequence[Any] = (), ci: float = 0.95,
                      n_boot: int = 2000) -> tuple[float, float, float]:
    array = clean(values)
    if array.size == 0:
        return np.nan, np.nan, np.nan
    if array.size == 1:
        return float(array[0]), np.nan, np.nan
    rng = rng_for(seed, "bmean", *key)
    means = array[rng.integers(0, array.size, size=(n_boot, array.size))].mean(axis=1)
    alpha = (1 - ci) / 2
    return float(array.mean()), float(np.quantile(means, alpha)), float(np.quantile(means, 1 - alpha))


def effect_label(value: float) -> str:
    if not np.isfinite(value):
        return ""
    for limit, label in ((0.01, "negligible"), (0.04, "weak"), (0.16, "moderate"), (0.36, "relatively strong"), (0.64, "strong")):
        if value < limit:
            return label
    return "very strong"


def kruskal(groups: Mapping[str, Any]) -> dict[str, Any]:
    data = {name: clean(values) for name, values in groups.items()}
    data = {name: values for name, values in data.items() if values.size > 0}
    total = sum(values.size for values in data.values())
    result: dict[str, Any] = {"k": len(data), "n": int(total), "H": np.nan, "df": len(data) - 1, "p": np.nan,
                              "epsilon2": np.nan, "magnitude": ""}
    if len(data) < 2 or total < 3:
        return result
    joined = np.concatenate(list(data.values()))
    if np.all(joined == joined[0]):
        result.update(H=0.0, p=1.0, epsilon2=0.0, magnitude=effect_label(0.0))
        return result
    statistic, p_value = sps.kruskal(*data.values())
    epsilon2 = float(statistic) / (total - 1)
    result.update(H=float(statistic), p=float(p_value), epsilon2=epsilon2, magnitude=effect_label(epsilon2))
    return result


def assignment_count(sizes: Sequence[int]) -> int:
    remaining = sum(sizes)
    count = 1
    for size in sizes:
        count *= math.comb(remaining, size)
        remaining -= size
    return count


def _assignments(positions: tuple[int, ...], sizes: tuple[int, ...]):
    if len(sizes) == 1:
        yield positions
        return
    for chosen in combinations(positions, sizes[0]):
        taken = set(chosen)
        rest = tuple(position for position in positions if position not in taken)
        for tail in _assignments(rest, sizes[1:]):
            yield chosen + tail


@lru_cache(maxsize=32)
def assignment_matrix(sizes: tuple[int, ...]) -> np.ndarray:
    total = sum(sizes)
    flat = [position for row in _assignments(tuple(range(total)), sizes) for position in row]
    return np.asarray(flat, dtype=np.int32).reshape(-1, total)


def _between_groups_statistic(ordered_ranks: np.ndarray, sizes: Sequence[int]) -> np.ndarray:
    statistic = np.zeros(ordered_ranks.shape[0])
    start = 0
    for size in sizes:
        statistic += ordered_ranks[:, start:start + size].sum(axis=1) ** 2 / size
        start += size
    return statistic


def kruskal_permutation(groups: Mapping[str, Any], *, seed: int, key: Sequence[Any] = (), exact_limit: int = 100000,
                        monte_carlo: int = 20000) -> dict[str, Any]:
    data = [clean(values) for values in groups.values()]
    data = [values for values in data if values.size > 0]
    sizes = tuple(values.size for values in data)
    result: dict[str, Any] = {"p": np.nan, "method": "none", "assignments": 0}
    if len(data) < 2:
        return result
    ranks = sps.rankdata(np.concatenate(data))
    observed = _between_groups_statistic(ranks[np.newaxis, :], sizes)[0]
    count = assignment_count(sizes)
    result["assignments"] = count
    tolerance = TIE_TOLERANCE * max(1.0, abs(observed))
    if count <= exact_limit:
        statistics = _between_groups_statistic(ranks[assignment_matrix(sizes)], sizes)
        result["p"] = float(np.count_nonzero(statistics >= observed - tolerance) / count)
        result["method"] = f"exact({count})"
        return result
    rng = rng_for(seed, "kw_permutation", *key)
    shuffled = rng.permuted(np.tile(ranks, (monte_carlo, 1)), axis=1)
    statistics = _between_groups_statistic(shuffled, sizes)
    result["p"] = float((1 + np.count_nonzero(statistics >= observed - tolerance)) / (monte_carlo + 1))
    result["method"] = f"monte_carlo({monte_carlo})"
    return result


def holm(p_values: Sequence[float]) -> np.ndarray:
    values = np.asarray(p_values, dtype=float)
    adjusted = np.empty(values.size)
    running = 0.0
    for rank, index in enumerate(np.argsort(values, kind="mergesort")):
        running = max(running, (values.size - rank) * values[index])
        adjusted[index] = min(1.0, running)
    return adjusted


def dunn(groups: Mapping[str, Any]) -> pd.DataFrame:
    names = [name for name, values in groups.items() if clean(values).size > 0]
    data = [clean(groups[name]) for name in names]
    if len(names) < 2:
        return pd.DataFrame(columns=DUNN_COLUMNS)
    joined = np.concatenate(data)
    total = joined.size
    ranks = sps.rankdata(joined)
    _, counts = np.unique(joined, return_counts=True)
    tie = float(np.sum(counts.astype(float) ** 3 - counts)) / (12.0 * (total - 1)) if total > 1 else 0.0
    variance = total * (total + 1) / 12.0 - tie
    bounds = np.cumsum([0] + [values.size for values in data])
    mean_ranks = [ranks[bounds[i]:bounds[i + 1]].mean() for i in range(len(data))]
    rows = []
    for i, j in combinations(range(len(names)), 2):
        error = math.sqrt(variance * (1 / data[i].size + 1 / data[j].size)) if variance > 0 else 0.0
        z_value = (mean_ranks[i] - mean_ranks[j]) / error if error > 0 else 0.0
        rows.append([names[i], names[j], data[i].size, data[j].size, mean_ranks[i], mean_ranks[j], z_value,
                     float(2 * sps.norm.sf(abs(z_value)))])
    frame = pd.DataFrame(rows, columns=DUNN_COLUMNS[:-1])
    frame["p_adj"] = holm(frame["p"].to_numpy())
    return frame


def cliffs_delta(first: Any, second: Any) -> float:
    a, b = clean(first), clean(second)
    if a.size == 0 or b.size == 0:
        return np.nan
    ranks = sps.rankdata(np.concatenate([a, b]))
    u_value = ranks[:a.size].sum() - a.size * (a.size + 1) / 2.0
    return float(2.0 * u_value / (a.size * b.size) - 1.0)


def cliffs_label(value: float) -> str:
    if not np.isfinite(value):
        return ""
    size = abs(value)
    if size < 0.147:
        return "negligible"
    if size < 0.33:
        return "small"
    if size < 0.474:
        return "medium"
    return "large"


def trapezoid_mwh(ts: Any, power_mw: Any, max_gap_s: float | None = None) -> dict[str, float]:
    times = np.asarray(ts, dtype=float)
    power = np.asarray(power_mw, dtype=float)
    keep = np.isfinite(times) & np.isfinite(power)
    times, power = times[keep], power[keep]
    order = np.argsort(times, kind="mergesort")
    times, power = times[order], power[order]
    if times.size < 2:
        return {"energy_mwh": 0.0, "covered_s": 0.0, "gap_s": 0.0, "n_gaps": 0, "n": int(times.size),
                "mean_power_mw": float(power.mean()) if power.size else np.nan}
    steps = np.diff(times)
    used = np.ones_like(steps, dtype=bool) if max_gap_s is None else steps <= max_gap_s
    energy = float(np.sum(steps[used] * (power[1:][used] + power[:-1][used]) / 2.0)) / 3600.0
    covered = float(steps[used].sum())
    return {"energy_mwh": energy, "covered_s": covered, "gap_s": float(steps[~used].sum()), "n_gaps": int((~used).sum()),
            "n": int(times.size), "mean_power_mw": energy * 3600.0 / covered if covered > 0 else float(power.mean())}


def first_exceeding(x_values: Any, y_values: Any, threshold: float) -> float:
    xs = np.asarray(x_values, dtype=float)
    ys = np.asarray(y_values, dtype=float)
    order = np.argsort(xs, kind="mergesort")
    xs, ys = xs[order], ys[order]
    above = np.where(np.isfinite(ys), ys > threshold, False)
    return float(xs[np.argmax(above)]) if above.any() else np.nan
