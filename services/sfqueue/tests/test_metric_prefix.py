from agri_common.metrics import new_registry
from agri_common.testing import FakeBroker, FakeClock
from sfqueue import SFConfig, StoreAndForward


def names(registry):
    return {family.name for family in registry.collect()}


def test_default_names_are_unchanged(tmp_path):
    registry = new_registry()
    StoreAndForward(FakeBroker().client("c"), SFConfig(db_path=str(tmp_path / "q.db")), registry=registry).close()
    assert names(registry) == {
        "sf_queue_length", "sf_oldest_message_age_seconds", "sf_store_enabled", "sf_link_up", "sf_drain_seconds",
        "sf_drains", "sf_dropped_messages", "sf_lost_messages", "sf_drained_messages", "sf_published_messages",
    }


def test_second_queue_in_one_registry_uses_its_prefix(tmp_path):
    registry = new_registry()
    broker = FakeBroker()
    first = StoreAndForward(broker.client("a"), SFConfig(db_path=str(tmp_path / "a.db")), registry=registry)
    second = StoreAndForward(broker.client("b"), SFConfig(db_path=str(tmp_path / "b.db")), registry=registry, metric_prefix="sync")
    found = names(registry)
    assert "sync_queue_length" in found and "sf_queue_length" in found
    assert {name for name in found if name.startswith("sync_")} == {"sync" + name[2:] for name in found if name.startswith("sf_")}
    first.close()
    second.close()


def test_status_messages_can_be_switched_off(tmp_path):
    clock = FakeClock()
    broker = FakeBroker()
    quiet = StoreAndForward(broker.client("q"), SFConfig(node="quiet", db_path=str(tmp_path / "q.db"), status_interval_s=1), clock=clock, status=False)
    loud = StoreAndForward(broker.client("l"), SFConfig(node="loud", db_path=str(tmp_path / "l.db"), status_interval_s=1), clock=clock)
    for _ in range(3):
        clock.advance(1)
        quiet.tick()
        loud.tick()
    assert broker.messages("agri/status/quiet") == []
    assert broker.messages("agri/status/loud")
    quiet.close()
    loud.close()
