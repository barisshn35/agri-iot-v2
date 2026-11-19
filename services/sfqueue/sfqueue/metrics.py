from __future__ import annotations

from typing import Callable

from agri_common.metrics import new_registry
from prometheus_client import CollectorRegistry, Counter, Gauge

DEFAULT_PREFIX = "sf"


class SFMetrics:
    def __init__(self, registry: CollectorRegistry | None = None, prefix: str = DEFAULT_PREFIX):
        self.registry = registry if registry is not None else new_registry()
        r = self.registry

        def named(name: str) -> str:
            return prefix + name.removeprefix(DEFAULT_PREFIX)

        self.queue_length = Gauge(named("sf_queue_length"), "Messages in the durable queue, unacknowledged ones included", registry=r)
        self.oldest_age = Gauge(named("sf_oldest_message_age_seconds"), "Age of the oldest queued message", registry=r)
        self.store_enabled = Gauge(named("sf_store_enabled"), "1 when store-and-forward is on", registry=r)
        self.link_up = Gauge(named("sf_link_up"), "1 when the broker link is up", registry=r)
        self.drain_seconds = Gauge(named("sf_drain_seconds"), "Link back up to queue empty, last completed drain", registry=r)
        self.drains = Counter(named("sf_drains"), "Completed drains", registry=r)
        self.dropped = Counter(named("sf_dropped_messages"), "Messages discarded because the queue was full", registry=r)
        self.lost = Counter(named("sf_lost_messages"), "Messages lost while offline with store-and-forward off", registry=r)
        self.drained = Counter(named("sf_drained_messages"), "Queued messages delivered and acknowledged", registry=r)
        published = Counter(named("sf_published_messages"), "publish calls by path", ["path"], registry=r)
        self.published_direct = published.labels("direct")
        self.published_queued = published.labels("queued")

    def bind(self, queue_length: Callable[[], float], oldest_age: Callable[[], float]) -> None:
        self.queue_length.set_function(queue_length)
        self.oldest_age.set_function(oldest_age)

    def value(self, name: str, **labels: str) -> float | None:
        return self.registry.get_sample_value(name, labels)
