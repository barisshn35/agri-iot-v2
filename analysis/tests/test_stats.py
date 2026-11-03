import math
from itertools import permutations

import numpy as np
import pandas as pd
import pytest
import scikit_posthocs
from scipy import stats as sps

from analysis import stats

GROUPS = {"a": [1, 2, 3], "b": [4, 5, 6], "c": [7, 8, 9]}


def test_percentiles_known_input():
    p50, p95, p99 = stats.percentiles(np.arange(1, 101))
    assert (p50, p95, p99) == (pytest.approx(50.5), pytest.approx(95.05), pytest.approx(99.01))
    assert np.isnan(stats.percentiles([])).all()


def test_bootstrap_is_seeded():
    values = np.random.default_rng(3).normal(10, 2, 400)
    first = stats.bootstrap_ci(values, seed=5, key=("g", 1), n_boot=500)
    assert first == stats.bootstrap_ci(values, seed=5, key=("g", 1), n_boot=500)
    assert first["mean_lo"] != stats.bootstrap_ci(values, seed=6, key=("g", 1), n_boot=500)["mean_lo"]
    assert first["ci_method"] == "bootstrap(500)"


def test_bootstrap_ci_known_normal_mean():
    values = np.random.default_rng(11).normal(100.0, 10.0, 2000)
    result = stats.bootstrap_ci(values, seed=1)
    half = 1.96 * values.std(ddof=1) / math.sqrt(values.size)
    assert result["mean_lo"] == pytest.approx(values.mean() - half, abs=0.08)
    assert result["mean_hi"] == pytest.approx(values.mean() + half, abs=0.08)


def test_large_sample_uses_order_statistics():
    values = np.random.default_rng(2).exponential(10.0, 30000)
    result = stats.bootstrap_ci(values, seed=1, max_n=20000)
    assert result["ci_method"] == "order-statistic"
    assert result["p95_lo"] < 10 * math.log(20) < result["p95_hi"]


def test_bootstrap_mean_small_samples():
    mean, low, high = stats.bootstrap_mean_ci([1.0, 2.0, 3.0], seed=1)
    assert mean == 2.0 and 1.0 <= low < 2.0 < high <= 3.0
    single = stats.bootstrap_mean_ci([5.0], seed=1)
    assert single[0] == 5.0 and np.isnan(single[1]) and np.isnan(single[2])


def test_kruskal_hand_computed():
    result = stats.kruskal(GROUPS)
    assert result["H"] == pytest.approx(7.2)
    assert result["p"] == pytest.approx(math.exp(-3.6))
    assert result["epsilon2"] == pytest.approx(7.2 / 8)
    assert result["magnitude"] == "very strong"


def test_stated_anchor_asymptotic_bound_and_exact_value():
    asymptotic = stats.kruskal(GROUPS)["p"]
    exact = stats.kruskal_permutation(GROUPS, seed=1)
    assert asymptotic == pytest.approx(0.027, abs=0.001)
    assert exact["assignments"] == 1680
    assert exact["method"] == "exact(1680)"
    assert exact["p"] == pytest.approx(6 / 1680)
    assert round(exact["p"], 3) == 0.004


def _hand_h(labels, values):
    ranks = sps.rankdata(values)
    total = 0.0
    for group in sorted(set(labels)):
        chosen = [rank for label, rank in zip(labels, ranks) if label == group]
        total += sum(chosen) ** 2 / len(chosen)
    return total


@pytest.mark.parametrize("values", [[1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 1, 2, 3, 3, 4, 7, 7, 9], [5, 1, 9, 2, 8, 3, 7, 4, 6]])
def test_exact_matches_independent_enumeration(values):
    groups = {"a": values[:3], "b": values[3:6], "c": values[6:]}
    labelings = set(permutations("aaabbbccc"))
    assert len(labelings) == 1680
    observed = _hand_h("aaabbbccc", values)
    extreme = sum(_hand_h(labeling, values) >= observed - 1e-9 for labeling in labelings)
    assert stats.kruskal_permutation(groups, seed=1)["p"] == pytest.approx(extreme / 1680)


def test_exact_handles_unequal_groups_and_identical_values():
    result = stats.kruskal_permutation({"a": [1, 2, 3], "b": [4, 5]}, seed=1)
    assert result["assignments"] == 10 and result["p"] == pytest.approx(2 / 10)
    assert stats.kruskal_permutation({"a": [1, 1], "b": [1, 1]}, seed=1)["p"] == 1.0
    assert stats.kruskal_permutation({"a": [1, 2]}, seed=1)["method"] == "none"


def test_monte_carlo_for_large_designs_is_seeded_and_close():
    rng = np.random.default_rng(9)
    groups = {name: rng.normal(mean, 1, 8) for name, mean in (("a", 0), ("b", 0.2), ("c", 0.8))}
    first = stats.kruskal_permutation(groups, seed=4, key=("k",), exact_limit=100000, monte_carlo=20000)
    assert first["method"] == "monte_carlo(20000)"
    assert first == stats.kruskal_permutation(groups, seed=4, key=("k",), exact_limit=100000, monte_carlo=20000)
    assert first["p"] != stats.kruskal_permutation(groups, seed=5, key=("k",), exact_limit=100000, monte_carlo=20000)["p"]
    small = {"a": [1, 2, 3], "b": [4, 5, 6], "c": [7, 8, 9]}
    estimate = stats.kruskal_permutation(small, seed=4, exact_limit=10, monte_carlo=20000)
    assert estimate["method"].startswith("monte_carlo")
    assert estimate["p"] == pytest.approx(6 / 1680, abs=0.0015)


def test_dunn_hand_computed_with_holm():
    table = stats.dunn(GROUPS).set_index(["group_a", "group_b"])
    error = math.sqrt(9 * 10 / 12 * (1 / 3 + 1 / 3))
    assert table.loc[("a", "b"), "z"] == pytest.approx(-3 / error)
    p_ab, p_ac = 2 * sps.norm.sf(3 / error), 2 * sps.norm.sf(6 / error)
    assert table.loc[("a", "c"), "p_adj"] == pytest.approx(3 * p_ac)
    assert table.loc[("a", "b"), "p_adj"] == pytest.approx(2 * p_ab)
    assert table.loc[("b", "c"), "p_adj"] == pytest.approx(2 * p_ab)


def test_dunn_matches_scikit_posthocs():
    rng = np.random.default_rng(9)
    groups = {name: np.round(rng.lognormal(mean, 0.5, 60), 0) for name, mean in (("edge", 1.0), ("fog", 1.2), ("cloud", 2.0))}
    ours = stats.dunn(groups).set_index(["group_a", "group_b"])["p_adj"]
    frame = pd.DataFrame([(name, value) for name, values in groups.items() for value in values], columns=["group", "value"])
    reference = scikit_posthocs.posthoc_dunn(frame, val_col="value", group_col="group", p_adjust="holm")
    for (first, second), value in ours.items():
        assert value == pytest.approx(reference.loc[first, second], rel=1e-9)


def test_holm_reference():
    assert stats.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])


def test_cliffs_delta():
    assert stats.cliffs_delta([1, 2, 3], [4, 5, 6]) == -1.0
    first, second = [1, 2, 2, 3, 5], [2, 2, 4]
    brute = sum((x > y) - (x < y) for x in first for y in second) / (len(first) * len(second))
    assert stats.cliffs_delta(first, second) == pytest.approx(brute)
    assert stats.cliffs_label(-0.5) == "large"


def test_trapezoid_constant_power_and_gap():
    times = np.arange(0, 3601, 1.0)
    assert stats.trapezoid_mwh(times, np.full(times.size, 1000.0))["energy_mwh"] == pytest.approx(1000.0)
    gapped = np.concatenate([np.arange(0, 61, 1.0), np.arange(361, 421, 1.0)])
    result = stats.trapezoid_mwh(gapped, np.full(gapped.size, 360.0), max_gap_s=5.0)
    assert result["n_gaps"] == 1 and result["gap_s"] == 301
    assert result["energy_mwh"] == pytest.approx(360.0 * 119 / 3600)


def test_first_exceeding():
    devices = [10, 50, 100, 500, 1000]
    assert stats.first_exceeding(devices, [100, 200, 600, 900, 2000], 500) == 100
    assert np.isnan(stats.first_exceeding(devices, [1, 2, 3, 4, 5], 500))
    assert stats.first_exceeding(devices[::-1], [2000, 900, 600, 200, 100], 500) == 100
