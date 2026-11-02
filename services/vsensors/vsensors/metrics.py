from __future__ import annotations

from agri_common.metrics import new_registry
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

LAG_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


class Metrics:
    def __init__(self, registry: CollectorRegistry | None = None):
        self.registry = registry if registry is not None else new_registry()
        r = self.registry
        self.published = Counter("vs_messages_published", "Readings accepted by the MQTT client", registry=r)
        self.publish_errors = Counter("vs_publish_errors", "Publishes not accepted, link down", registry=r)
        self.bytes = Counter("vs_payload_bytes", "Reading payload bytes", registry=r)
        self.skipped = Counter("vs_skipped_ticks", "Readings skipped because the scheduler fell behind by more than one period", registry=r)
        self.commands = Counter("vs_commands_received", "Commands applied", registry=r)
        self.commands_ignored = Counter("vs_commands_ignored", "Invalid commands", registry=r)
        self.commands_duplicate = Counter("vs_commands_duplicate", "Commands delivered again, not applied again", registry=r)
        self.confirmations = Counter("vs_confirmations_published", "Confirmations on the actuator topic", registry=r)
        self.anomalies = Counter("vs_anomalies_injected", "Anomalous readings by kind", ["kind"], registry=r)
        self.lag = Histogram("vs_schedule_lag_seconds", "Publish time minus scheduled time", buckets=LAG_BUCKETS, registry=r)
        self.devices = Gauge("vs_devices", "Devices in the fleet", registry=r)
        self.target_rate = Gauge("vs_target_rate_messages", "Expected readings per second", registry=r)

    def value(self, name: str, **labels: str) -> float:
        return self.registry.get_sample_value(name, labels) or 0.0
