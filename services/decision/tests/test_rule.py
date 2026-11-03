import json
from pathlib import Path

import agri_common
import pytest

from decision.config import RuleConfig
from decision.rule import IrrigationRule

DOCUMENT = json.loads((Path(agri_common.__file__).parent / "testdata" / "rule_vectors.json").read_text(encoding="utf-8"))
START = 1_760_000_000.0


def test_defaults_are_the_published_parameters():
    parameters = DOCUMENT["parameters"]
    config = RuleConfig()
    assert config.open_below == parameters["open_below"]
    assert config.close_above == parameters["close_above"]
    assert config.min_open_s == parameters["min_open_s"]
    assert config.min_closed_s == parameters["min_closed_s"]


@pytest.mark.parametrize("case", DOCUMENT["cases"], ids=lambda c: c["name"])
def test_shared_vectors(case):
    rule = IrrigationRule()
    for step in case["steps"]:
        assert rule.evaluate("d", step["soil"], START + step["t"]) == step["expect"], step


def test_devices_are_independent():
    rule = IrrigationRule()
    assert rule.evaluate("a", 10.0, START) == "open"
    assert rule.evaluate("b", 10.0, START) == "open"
    assert rule.evaluate("a", 50.0, START + 60) == "close"
    assert rule.evaluate("b", 40.0, START + 60) is None


def test_restore_returns_to_the_previous_state():
    rule = IrrigationRule()
    assert rule.evaluate("a", 10.0, START) == "open"
    rule.restore("a", False, None)
    assert rule.evaluate("a", 10.0, START + 1) == "open"


def test_older_reading_cannot_satisfy_the_hold():
    rule = IrrigationRule()
    assert rule.evaluate("a", 10.0, START) == "open"
    assert rule.evaluate("a", 50.0, START - 100) is None
