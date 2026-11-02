from __future__ import annotations

from pathlib import Path

import pytest

from agri_exp.matrix import RE_RUN_ID, MatrixError, build_matrix, format_duration, load_matrix, parse_duration, plan_order

MATRICES = Path(__file__).resolve().parents[1] / "matrices"


def minimal(**overrides):
    data = {"name": "m", "experiments": [{"name": "a", "factors": {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5]}}]}
    data["experiments"][0].update(overrides)
    return data


def test_pilot_is_exactly_ten_runs():
    matrix = load_matrix(MATRICES / "pilot.yml")
    assert len(matrix.conditions) == 10
    latency = [c for c in matrix.conditions if c.experiment == "latency"]
    outage = [c for c in matrix.conditions if c.experiment == "outage"]
    assert {(c.arch, c.profile, c.devices) for c in latency} == {
        (arch, profile, 10) for arch in ("edge", "fog", "cloud") for profile in ("good", "poor")
    }
    assert len(latency) == 6
    assert {(c.arch, c.store_forward, c.outage_s) for c in outage} == {
        (arch, store_forward, 30) for arch in ("fog", "cloud") for store_forward in (True, False)
    }
    assert len(outage) == 4


def test_full_counts_match_the_specification():
    matrix = load_matrix(MATRICES / "full.yml")
    latency = [c for c in matrix.conditions if c.experiment == "latency"]
    outage = [c for c in matrix.conditions if c.experiment == "outage"]
    assert len(latency) == 270
    assert len(outage) == 54
    assert len(matrix.conditions) == 324
    assert matrix.condition_count() == 108
    assert {c.experiment for c in matrix.conditions} == {"latency", "outage"}
    assert {c.devices for c in latency} == {10, 50, 100, 500, 1000}
    assert {c.interval_s for c in latency} == {1.0, 5.0}
    assert {c.outage_s for c in outage} == {30, 120, 600}
    assert {c.rep for c in matrix.conditions} == {0, 1, 2}


def test_full_measurement_window_is_at_least_ten_minutes():
    matrix = load_matrix(MATRICES / "full.yml")
    assert min(c.window_s() for c in matrix.conditions) >= 600


def test_run_ids_obey_the_vsensors_rule():
    for name in ("pilot.yml", "full.yml"):
        for condition in load_matrix(MATRICES / name).conditions:
            assert RE_RUN_ID.fullmatch(condition.run_id), condition.run_id


def test_repetitions_are_spread_into_rounds_and_order_is_seeded():
    matrix = load_matrix(MATRICES / "full.yml")
    plan = matrix.plan()
    reps = [c.rep for c in plan]
    assert reps == sorted(reps)
    rounds = [[c.base_key for c in plan if c.rep == rep] for rep in (0, 1, 2)]
    assert set(rounds[0]) == set(rounds[1]) == set(rounds[2])
    assert rounds[0] != rounds[1]
    assert rounds[0] != sorted(rounds[0])
    assert [c.run_id for c in load_matrix(MATRICES / "full.yml").plan()] == [c.run_id for c in plan]
    other = plan_order(matrix.conditions, matrix.seed + 1)
    assert [c.run_id for c in other] != [c.run_id for c in plan]


def test_seed_does_not_depend_on_order_and_differs_per_run():
    matrix = load_matrix(MATRICES / "full.yml")
    assert len({c.seed for c in matrix.conditions}) == 324
    again = load_matrix(MATRICES / "full.yml").by_run_id()
    assert all(again[c.run_id].seed == c.seed for c in matrix.conditions)


@pytest.mark.parametrize(
    "overrides",
    [
        {"factors": {"arch": ["mars"], "profile": ["good"], "devices": [10], "interval_s": [5]}},
        {"factors": {"arch": ["fog"], "profile": ["windy"], "devices": [10], "interval_s": [5]}},
        {"factors": {"arch": ["fog"], "profile": ["good"], "devices": [0], "interval_s": [5]}},
        {"factors": {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [9]}},
        {"factors": {"arch": ["fog"], "profile": ["good"], "devices": [10]}},
        {"factors": {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5], "rate_hz": [1]}},
        {"factors": {"arch": ["fog", "fog"], "profile": ["good"], "devices": [10], "interval_s": [5]}},
        {"factors": {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5], "outage_s": ["1.5s"]}},
        {"factors": {"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5], "store_forward": ["maybe"]}},
        {"kind": "energy"},
        {"repetitions": 0},
        {"outage_mode": "cable"},
        {"anomaly_rate": 1.5},
        {"timing": {"unknown_s": 1}},
    ],
)
def test_bad_matrices_are_rejected(overrides):
    with pytest.raises(MatrixError):
        build_matrix(minimal(**overrides))


def test_duplicate_experiment_is_rejected():
    data = minimal()
    data["experiments"].append(dict(data["experiments"][0]))
    with pytest.raises(MatrixError):
        build_matrix(data)


def test_store_forward_without_outage_warns():
    matrix = build_matrix(minimal(factors={"arch": ["fog"], "profile": ["good"], "devices": [10], "interval_s": [5], "store_forward": [True, False]}))
    assert matrix.warnings


def test_bad_alias_maps_to_poor():
    matrix = build_matrix(minimal(factors={"arch": ["fog"], "profile": ["bad"], "devices": [10], "interval_s": [5]}))
    assert matrix.conditions[0].profile == "poor"


def test_durations():
    assert parse_duration("2m") == 120
    assert parse_duration("30s") == 30
    assert parse_duration(10) == 10
    with pytest.raises(MatrixError):
        parse_duration("soon")
    assert format_duration(280800) == "3 d 6 h 0 min"
    assert format_duration(2670) == "44 min 30 s"
