import pytest

from agri_common.testing import FakeBroker, FakeClock
from vsensors.config import Settings
from vsensors.fleet import Fleet

EDGE = "edge1"
PREFIX = f"raw/agri/{EDGE}"


def settings(**changes):
    values = {"placement": "fog", "edge_id": EDGE, "labels_path": "", "metrics_port": 0, "devices": 5, "interval_s": 1.0, "duration_s": 60.0, "run_id": "r1"}
    values.update(changes)
    return Settings(**values)


def drive(fleet, clock, during=None, step=0.1):
    fleet.start()
    while not fleet.finished:
        wait = fleet.step()
        clock.advance(max(wait, 0.001) if step is None else min(max(wait, 0.001), step))
        if during:
            during(clock.now())
    fleet.close()
    return fleet.summary()


def run_fleet(values=None, series=None, during=None, broker=None, clock=None):
    clock = clock or FakeClock()
    broker = broker or FakeBroker()
    fleet = Fleet(values or settings(), broker.client(f"vsensors-{EDGE}"), clock=clock, series=series)
    summary = drive(fleet, clock, (lambda t: during(fleet, broker, t)) if during else None)
    return summary, broker, fleet


def readings(broker):
    return broker.payloads(f"{PREFIX}/sensors/+")


@pytest.fixture
def labels_file(tmp_path):
    return str(tmp_path / "labels.csv")
