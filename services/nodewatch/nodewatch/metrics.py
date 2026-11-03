from __future__ import annotations

from agri_common.metrics import new_registry
from prometheus_client import CollectorRegistry, Counter, Gauge


class Metrics:
    def __init__(self, registry: CollectorRegistry | None = None):
        self.registry = registry if registry is not None else new_registry()
        r = self.registry
        self.node_up = Gauge("nodewatch_node_up", "1 while the node sends heartbeats", ["target"], registry=r)
        self.last_seen = Gauge("nodewatch_last_seen_timestamp_seconds", "Arrival time of the last heartbeat", ["target"], registry=r)
        self.heartbeats = Counter("nodewatch_heartbeats", "Heartbeats received", ["target"], registry=r)
        self.events = Counter("nodewatch_events", "Events raised", ["event", "target"], registry=r)
        self.ignored = Counter("nodewatch_ignored_messages", "Messages not counted as a heartbeat", ["reason"], registry=r)
        self.link_up = Gauge("nodewatch_link_up", "1 when the broker link is up", registry=r)

    def value(self, name: str, **labels: str) -> float | None:
        return self.registry.get_sample_value(name, labels)
