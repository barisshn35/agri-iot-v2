import pytest

from agri_common.testing import FakeBroker, FakeClock
from sfqueue import SFConfig, StoreAndForward


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def broker():
    return FakeBroker()


@pytest.fixture
def make_sf(tmp_path, clock, broker):
    created = []

    def factory(client=None, **settings):
        settings.setdefault("node", "gw-fog")
        settings.setdefault("db_path", str(tmp_path / "sf.db"))
        client = client or broker.client("pub")
        sf = StoreAndForward(client, SFConfig(**settings), clock=clock)
        created.append(sf)
        return sf, client

    yield factory
    for sf in created:
        sf.close()


def run_for(sf, clock, seconds, step=0.05, live=None):
    for _ in range(round(seconds / step)):
        clock.advance(step)
        if live:
            live(clock())
        sf.tick()


def bodies(broker, topic_filter="agri/sensors/+"):
    return [m.payload for m in broker.messages(topic_filter)]
