import random

import pytest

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
