import random

import numpy as np
import pytest
from sklearn.ensemble import IsolationForest

from decision.anomaly import AnomalyDetector, feature_row
from decision.config import AnomalyConfig


def feed(detector, count, device="d", seed=1):
    rng = random.Random(seed)
    return [detector.score(device, 40 + rng.gauss(0, 0.3), 20 + rng.gauss(0, 0.2), 60 + rng.gauss(0, 0.5)) for _ in range(count)]


def test_configuration_is_the_specified_one():
    config = AnomalyConfig()
    assert (config.window, config.min_train, config.retrain_every) == (120, 60, 60)
    assert (config.contamination, config.n_estimators, config.seed) == (0.02, 100, 42)


def test_feature_row():
    assert feature_row(40.0, 20.0, 60.0, None) == [40.0, 20.0, 60.0, 0.0]
    assert feature_row(40.0, 20.0, 60.0, 39.0) == [40.0, 20.0, 60.0, 1.0]


def test_feature_row_with_soil_temperature():
    assert feature_row(40.0, None, None, 39.0, 18.0) == [40.0, 18.0, 1.0]
    assert feature_row(None, None, None, None, 18.0) == [18.0]
    assert feature_row(40.0, 20.0, 60.0, 39.0, None) == [40.0, 20.0, 60.0, 1.0]


def test_first_training_after_60_samples_and_no_score_before():
    detector = AnomalyDetector()
    results = feed(detector, 60)
    assert results == [None] * 60
    assert detector.devices["d"].trainings == 1
    assert feed(detector, 1)[0] is not None


def test_retrain_every_60_new_samples():
    trainings = []
    detector = AnomalyDetector(on_train=trainings.append)
    feed(detector, 59)
    assert len(trainings) == 0
    feed(detector, 1)
    assert len(trainings) == 1
    feed(detector, 59)
    assert len(trainings) == 1
    feed(detector, 1)
    assert len(trainings) == 2


def test_window_is_bounded_to_120():
    detector = AnomalyDetector()
    feed(detector, 200)
    assert len(detector.devices["d"].rows) == 120


def test_models_are_per_device():
    detector = AnomalyDetector()
    feed(detector, 60, device="a")
    assert detector.devices["a"].model is not None
    assert detector.score("b", 40.0, 20.0, 60.0) is None


def test_clear_outlier_is_flagged_and_normal_is_not():
    detector = AnomalyDetector()
    feed(detector, 120)
    outlier = detector.score("d", 95.0, 60.0, 5.0)
    assert outlier.is_anomaly is True and outlier.score < 0
    normal = detector.score("d", 40.0, 20.0, 60.0)
    assert normal.is_anomaly is False and normal.score >= 0


def test_fixed_seed_is_reproducible():
    first, second = AnomalyDetector(), AnomalyDetector()
    assert [r.score for r in feed(first, 80) if r] == pytest.approx([r.score for r in feed(second, 80) if r], abs=0)


def test_all_three_fields_give_the_same_scores_as_the_four_column_model():
    rng = random.Random(9)
    readings = [(40 + rng.gauss(0, 0.3), 20 + rng.gauss(0, 0.2), 60 + rng.gauss(0, 0.5)) for _ in range(70)]
    rows, previous = [], None
    for soil, temp, humidity in readings:
        rows.append([soil, temp, humidity, 0.0 if previous is None else soil - previous])
        previous = soil
    model = IsolationForest(n_estimators=100, contamination=0.02, random_state=42).fit(np.asarray(rows[:60], dtype=float))
    expected = model.decision_function(np.asarray(rows[60:], dtype=float))
    detector = AnomalyDetector()
    results = [detector.score("d", *reading) for reading in readings]
    assert results[:60] == [None] * 60
    assert [result.score for result in results[60:]] == pytest.approx(list(expected), abs=0)


def test_n1_model_uses_soil_its_change_and_soil_temperature():
    rng = random.Random(9)
    readings = [(40 + rng.gauss(0, 0.3), 18 + rng.gauss(0, 0.1)) for _ in range(70)]
    rows, previous = [], None
    for soil, soil_temp in readings:
        rows.append([soil, soil_temp, 0.0 if previous is None else soil - previous])
        previous = soil
    model = IsolationForest(n_estimators=100, contamination=0.02, random_state=42).fit(np.asarray(rows[:60], dtype=float))
    expected = model.decision_function(np.asarray(rows[60:], dtype=float))
    detector = AnomalyDetector()
    results = [detector.score("n1", soil, None, None, soil_temp) for soil, soil_temp in readings]
    assert results[:60] == [None] * 60
    assert detector.devices["n1"].model.n_features_in_ == 3
    assert [result.score for result in results[60:]] == pytest.approx(list(expected), abs=0)


def test_soil_temperature_outlier_lowers_the_score():
    detector = AnomalyDetector()
    rng = random.Random(4)
    for _ in range(120):
        detector.score("n1", 40 + rng.gauss(0, 0.3), None, None, 18 + rng.gauss(0, 0.1))
    window = detector.devices["n1"]
    soil = window.previous_soil
    normal, outlier = window.model.decision_function(np.asarray([[soil, 18.0, 0.0], [soil, 45.0, 0.0]]))
    assert outlier < normal - 0.1


def test_failed_soil_temperature_starts_a_new_window():
    detector = AnomalyDetector()
    for _ in range(70):
        detector.score("n1", 40.0, None, None, 18.0)
    assert detector.devices["n1"].model.n_features_in_ == 3
    assert detector.score("n1", 40.0, None, None, None) is None
    window = detector.devices["n1"]
    assert window.model is None and window.fields == (True, False, False, False)


def test_feature_row_holds_only_what_was_sent():
    assert feature_row(40.0, None, None, 39.0) == [40.0, 1.0]
    assert feature_row(40.0, None, None, None) == [40.0, 0.0]
    assert feature_row(None, 20.0, 60.0, 39.0) == [20.0, 60.0]
    assert feature_row(0.0, None, None, 1.0) == [0.0, -1.0]


@pytest.mark.parametrize(
    "fields, columns",
    [
        ((True, False, False), 2),
        ((False, True, True), 2),
        ((True, True, False), 3),
    ],
)
def test_model_is_trained_on_the_fields_the_device_sends(fields, columns):
    detector = AnomalyDetector()
    rng = random.Random(3)
    for _ in range(60):
        values = [40 + rng.gauss(0, 0.3), 20 + rng.gauss(0, 0.2), 60 + rng.gauss(0, 0.5)]
        assert detector.score("d", *[value if keep else None for value, keep in zip(values, fields)]) is None
    window = detector.devices["d"]
    assert window.model.n_features_in_ == columns
    assert {len(row) for row in window.rows} == {columns}
    assert detector.score("d", *[value if keep else None for value, keep in zip((40.0, 20.0, 60.0), fields)]) is not None


def test_n1_shaped_outlier_is_flagged():
    detector = AnomalyDetector()
    rng = random.Random(4)
    for _ in range(120):
        detector.score("n1", 40 + rng.gauss(0, 0.3), None, None)
    assert detector.score("n1", 95.0, None, None).is_anomaly is True


def test_field_set_change_starts_a_new_window_without_a_crash():
    detector = AnomalyDetector()
    feed(detector, 90)
    assert detector.devices["d"].model is not None
    assert detector.score("d", 40.0, None, None) is None
    window = detector.devices["d"]
    assert window.model is None and window.fields == (True, False, False, False)
    assert list(window.rows) == [[40.0, 0.0]]
    for _ in range(59):
        assert detector.score("d", 40.0, None, None) is None
    assert detector.devices["d"].model.n_features_in_ == 2
    assert detector.score("d", 40.0, None, None) is not None
    assert detector.score("d", 40.0, 20.0, 60.0) is None
    assert len(detector.devices["d"].rows) == 1


def test_reading_with_none_of_the_three_leaves_the_model_alone():
    detector = AnomalyDetector()
    feed(detector, 60)
    model = detector.devices["d"].model
    assert detector.score("d", None, None, None) is None
    assert detector.devices["d"].model is model
    assert len(detector.devices["d"].rows) == 60
    assert detector.score("new", None, None, None) is None
    assert "new" not in detector.devices
