from __future__ import annotations

from agri_common.metrics import new_registry
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

LATENCY_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300, 600)
FAST_BUCKETS = (0.0001, 0.00025, 0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 1)
TRAIN_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)


class Metrics:
    def __init__(self, placement: str, store_and_forward: str, registry: CollectorRegistry | None = None):
        self.registry = registry if registry is not None else new_registry()
        r = self.registry
        Gauge("decision_info", "Static decision service information, value 1", ["placement", "store_and_forward"], registry=r).labels(
            placement, store_and_forward
        ).set(1)
        self.messages = Counter("decision_messages", "Messages handled", ["kind", "result"], registry=r)
        self.commands = Counter("decision_commands", "Valve commands issued", ["action"], registry=r)
        self.ack_timeouts = Counter("decision_ack_timeouts", "Commands without a confirmation in time", registry=r)
        self.results = Counter("decision_results", "Result records published", registry=r)
        self.anomalies = Counter("decision_anomalies", "Readings flagged as anomalous", registry=r)
        self.dropped_scores = Counter("decision_anomaly_dropped", "Readings not scored because the scoring queue was full", registry=r)
        self.outputs = Counter("decision_outputs", "Outputs by publish outcome", ["kind", "outcome"], registry=r)
        self.latency = Histogram("decision_latency_seconds", "t_decision minus t_sensor", buckets=LATENCY_BUCKETS, registry=r)
        self.processing = Histogram("decision_processing_seconds", "Rule time per reading", buckets=FAST_BUCKETS, registry=r)
        self.end_to_end = Histogram("decision_e2e_seconds", "t_actuator minus t_sensor", buckets=LATENCY_BUCKETS, registry=r)
        self.inference = Histogram("decision_inference_seconds", "Isolation Forest scoring time per reading", buckets=FAST_BUCKETS, registry=r)
        self.training = Histogram("decision_training_seconds", "Isolation Forest training time", buckets=TRAIN_BUCKETS, registry=r)
        self.pending = Gauge("decision_pending_confirmations", "Commands waiting for a confirmation", registry=r)
        self.score_queue = Gauge("decision_anomaly_queue", "Readings waiting for scoring", registry=r)

    def add_anomaly_mode(self, mode: str) -> None:
        Gauge("decision_anomaly_mode", "Where Isolation Forest scoring runs, value 1", ["mode"], registry=self.registry).labels(mode).set(1)

    def value(self, name: str, **labels: str) -> float:
        return self.registry.get_sample_value(name, labels) or 0.0


class SyncMetrics:
    def __init__(self, registry: CollectorRegistry, summary_s: int):
        r = registry
        Gauge("sync_info", "Upstream sync settings of this service, value 1", ["role", "upstream_sync", "summary_s"], registry=r).labels(
            "producer", "on", str(summary_s)
        ).set(1)
        self.produced = Counter("sync_produced_messages", "Sync messages produced", ["kind"], registry=r)
        self.handoff = Counter("sync_handoff_messages", "Sync messages handed to the local broker by publish outcome", ["kind", "outcome"], registry=r)
