from __future__ import annotations

from typing import Callable

from agri_common.metrics import new_registry
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


class Metrics:
    def __init__(self, placement: str, publisher: str, registry: CollectorRegistry | None = None):
        self.registry = registry if registry is not None else new_registry()
        r = self.registry
        Gauge("gw_info", "Static gateway information, value 1", ["placement", "publisher"], registry=r).labels(placement, publisher).set(1)
        self.received = Counter("gw_received_messages", "Messages received from devices", ["kind"], registry=r)
        self.invalid = Counter("gw_invalid_messages", "Messages rejected", ["kind", "reason"], registry=r)
        self.filtered = Counter("gw_filtered_messages", "Messages of devices outside DEVICE_FILTER", ["kind"], registry=r)
        self.duplicates = Counter("gw_deduplicated_messages", "Repeated deliveries dropped", ["kind"], registry=r)
        self.routed = Counter("gw_routed_messages", "Messages handed to the publisher", ["kind", "outcome"], registry=r)
        self.route_latency = Histogram("gw_route_latency_seconds", "Time spent handling one uplink message", buckets=LATENCY_BUCKETS, registry=r)
        self.commands_received = Counter("gw_commands_received", "Commands received from the decision side", registry=r)
        self.commands_forwarded = Counter("gw_commands_forwarded", "Commands sent to devices", registry=r)
        self.commands_dropped = Counter("gw_commands_dropped", "Commands not forwarded", ["reason"], registry=r)
        self.link_up = Gauge("gw_link_up", "1 when the broker link is up", ["link"], registry=r)

    def bind_link(self, link: str, is_up: Callable[[], bool]) -> None:
        self.link_up.labels(link).set_function(lambda: 1 if is_up() else 0)

    def value(self, name: str, **labels: str) -> float:
        return self.registry.get_sample_value(name, labels) or 0.0
