import pytest

from app.analytics import (RANGES, compute_window, gap_threshold, integrate_energy, intervals_from_transitions,
                           mark_gaps, nice_step, percentile, rate_interval, summarize)
from app.prom import QUERIES, build_query


@pytest.mark.parametrize("raw,expected", [
    (0.3, 1), (1.4, 1), (1.6, 2), (3.4, 2), (3.6, 5), (4.5, 5), (8, 10), (12.6, 15), (24, 30),
    (44, 30), (46, 60), (90, 120), (400, 300), (604.8, 600), (1300, 900), (2700, 3600),
    (8000, 7200), (9500, 10800), (40000, 43200), (100000, 86400),
])
def test_nice_step(raw, expected):
    assert nice_step(raw) == expected


@pytest.mark.parametrize("range_key,points,step", [
    ("5m", 1000, 5),
    ("1h", 800, 5),
    ("1h", 300, 10),
    ("6h", 1000, 15),
    ("24h", 1000, 60),
    ("7d", 1000, 600),
    ("7d", 50, 10800),
    ("2d", 5, 3600),
])
def test_compute_window_step(range_key, points, step):
    w = compute_window(RANGES[range_key], points, 5, now=1_760_000_123.4)
    assert w.step == step
    assert w.end % step == 0 and w.start % step == 0
    assert w.end <= 1_760_000_123.4 < w.end + step
    assert w.end - w.start >= RANGES[range_key]


def test_alignment_stable_between_refreshes():
    a = compute_window(3600, 800, 5, now=1_760_000_001)
    b = compute_window(3600, 800, 5, now=1_760_000_004)
    assert (a.start, a.end) == (b.start, b.end)


def test_rate_interval_like_grafana():
    assert rate_interval(5, 5) == 20
    assert rate_interval(15, 5) == 20
    assert rate_interval(30, 5) == 35
    assert rate_interval(600, 5) == 605
    w = compute_window(7 * 86400, 1000, 5, now=1_760_000_000)
    assert w.rate_window == 605


def test_promql_whitelist_only_injects_integer_window():
    assert "[35s]" in build_query("cpu", 35)
    assert build_query("ram", 35) == QUERIES["ram"]
    with pytest.raises(KeyError):
        build_query('up) or vector(1', 20)


def test_gap_marking_vs_sparse():
    regular = [(t, 1.0) for t in range(0, 100, 5)] + [(t, 1.0) for t in range(200, 300, 5)]
    out = mark_gaps(regular, step=5)
    assert [p for p in out if p[1] is None] == [[100, None]]
    sparse = [(t, 1.0) for t in range(0, 300, 30)]
    assert all(v is not None for _, v in mark_gaps(sparse, step=5))
    assert gap_threshold([0, 30, 60, 90], 5) == 90
    assert mark_gaps([], 5) == []


def test_percentiles():
    vals = list(range(1, 11))
    assert percentile(vals, 50) == pytest.approx(5.5)
    assert percentile(vals, 95) == pytest.approx(9.55)
    assert percentile(vals, 99) == pytest.approx(9.91)
    assert percentile([7.0], 99) == 7.0
    assert percentile([], 50) is None
    s = summarize([3, 1, 2])
    assert s["n"] == 3 and s["mean"] == 2 and s["p50"] == 2 and s["min"] == 1 and s["max"] == 3
    assert summarize([])["mean"] is None


def test_energy_constant_power():
    samples = [(float(t), 100.0, ("fog", 0)) for t in range(0, 3601, 10)]
    e = integrate_energy(samples, max_gap_s=120)
    assert e[("fog", 0)]["energy_mwh"] == pytest.approx(100.0)
    assert e[("fog", 0)]["seconds"] == pytest.approx(3600.0)
    assert e[("fog", 0)]["avg_mw"] == pytest.approx(100.0)


def test_energy_linear_ramp_trapezoid():
    samples = [(float(t), t / 10.0, ("fog", 1)) for t in range(0, 3601, 60)]
    assert integrate_energy(samples, 120)[("fog", 1)]["energy_mwh"] == pytest.approx(180.0)


def test_energy_skips_gaps_and_splits_modes():
    samples = [(0.0, 200.0, ("fog", 0)), (60.0, 200.0, ("fog", 0)),
               (600.0, 100.0, ("fog", 1)), (660.0, 100.0, ("fog", 1))]
    e = integrate_energy(samples, max_gap_s=120)
    assert e[("fog", 0)]["energy_mwh"] == pytest.approx(200 * 60 / 3600)
    assert e[("fog", 1)]["energy_mwh"] == pytest.approx(100 * 60 / 3600)
    assert sum(m["seconds"] for m in e.values()) == pytest.approx(120)


def test_energy_clipped_to_range():
    samples = [(0.0, 100.0, ("fog", 0)), (100.0, 100.0, ("fog", 0))]
    e = integrate_energy(samples, 120, start=50, end=1000)
    assert e[("fog", 0)]["energy_mwh"] == pytest.approx(100 * 50 / 3600)


def test_intervals_from_transitions():
    ev = [(10, "open"), (20, "open"), (30, "close"), (40, "close"), (50, "open")]
    assert intervals_from_transitions(ev, "open", "close", 99) == [[10, 30], [50, None]]
