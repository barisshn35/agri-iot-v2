from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from agri_common import schema
from agri_common import sync as sync_messages
from agri_common.dedup import DedupCache
from agri_common.mqtt import BrokerClient
from agri_common.schema import InvalidMessage
from agri_common.timeutil import to_ts
from sfqueue import StoreAndForward

from .config import Config
from .metrics import Metrics, SyncMetrics
from .rule import IrrigationRule
from .scoring import Outcome, ProcessScorer

if TYPE_CHECKING:
    from .anomaly import AnomalyDetector

log = logging.getLogger("decision")

SENSORS = "agri/sensors/+"
ACTUATOR = "agri/actuator/+"


@dataclass
class Pending:
    msg_id: str
    action: str
    t_sensor: float
    t_decision: float
    deadline: float
    previous_open: bool
    previous_changed_at: Optional[float]


class DecisionService:
    def __init__(
        self,
        config: Config,
        client: BrokerClient,
        detector: Optional[AnomalyDetector] = None,
        clock: Callable[[], float] = time.time,
        anomaly_inline: bool = False,
        scorer_target: Optional[Callable[..., None]] = None,
    ):
        self.config = config
        self.client = client
        self.clock = clock
        self.metrics = Metrics(config.placement, config.store_and_forward)
        self.publisher = StoreAndForward(client, config.sf, clock=clock, registry=self.metrics.registry)
        self.rule = IrrigationRule()
        self.detector = detector
        if detector is not None:
            detector.on_train = self.metrics.training.observe
        self.anomaly_inline = anomaly_inline
        self.readings = DedupCache(config.dedup_size)
        self.pending: dict[str, Pending] = {}
        self.confirmed = DedupCache(config.dedup_size)
        self._lock = threading.Lock()
        self._scores: queue.Queue = queue.Queue(maxsize=config.anomaly_queue_size)
        self._worker: Optional[threading.Thread] = None
        self.fatal: Optional[str] = None
        self.scorer: Optional[ProcessScorer] = None
        if config.anomaly_mode == "process":
            if detector is not None:
                raise ValueError("ANOMALY_MODE=process scores in a child process and takes no detector")
            extra = {} if scorer_target is None else {"target": scorer_target}
            self.scorer = ProcessScorer(config.anomaly_queue_size, self._on_outcome, self._on_scorer_failure, **extra)
            self.metrics.add_anomaly_mode(config.anomaly_mode)
        self.sync: Optional[sync_messages.SummaryWindows] = None
        self.sync_metrics: Optional[SyncMetrics] = None
        if config.sync.active:
            self.sync = sync_messages.SummaryWindows(config.node_id, config.placement, config.sync.summary_s)
            self.sync_metrics = SyncMetrics(self.metrics.registry, config.sync.summary_s)

    def start(self, run_loop: bool = True) -> None:
        if self.scorer is not None:
            self.scorer.start()
        self.client.subscribe(SENSORS, 1, self.on_sensor)
        self.client.subscribe(ACTUATOR, 1, self.on_confirmation)
        if self.detector is not None and not self.anomaly_inline:
            self._worker = threading.Thread(target=self._score_loop, name="anomaly", daemon=True)
            self._worker.start()
        self.publisher.start(run_loop=run_loop)
        log.info(
            "placement=%s node=%s store_and_forward=%s devices=%s",
            self.config.placement, self.config.node_id, self.config.store_and_forward, ",".join(self.config.device_filter.patterns),
        )
        if self.sync is not None:
            log.info("upstream sync on, summary window %d s", self.config.sync.summary_s)

    def stop(self) -> None:
        if self.scorer is not None:
            self.scorer.stop()
        if self._worker is not None:
            self._scores.put(None)
            self._worker.join(timeout=5)
            self._worker = None
        self.publisher.stop()

    def tick(self) -> None:
        with self._lock:
            self._expire_confirmations(self.clock())
        self.metrics.score_queue.set(self._scores.qsize() if self.scorer is None else self.scorer.qsize())
        if self.sync is not None:
            for summary in self.sync.due(self.clock()):
                self._publish_sync(summary)

    def on_sensor(self, topic: str, payload: bytes) -> None:
        metrics = self.metrics
        try:
            reading = self._parse("sensor", topic, payload)
        except InvalidMessage as exc:
            metrics.messages.labels("sensor", f"rejected_{exc.reason}").inc()
            return
        device_id = reading["device_id"]
        if not self.config.device_filter.allows(device_id):
            metrics.messages.labels("sensor", "filtered").inc()
            return
        if reading["arch"] != self.config.placement:
            metrics.messages.labels("sensor", "wrong_arch").inc()
            return
        if self.readings.seen((device_id, reading["msg_id"])):
            metrics.messages.labels("sensor", "duplicate").inc()
            return
        metrics.messages.labels("sensor", "ok").inc()
        if self.sync is not None:
            self.sync.add_reading(reading, self.clock())
        self.accept_reading(reading)

    def accept_reading(self, reading: dict[str, Any]) -> None:
        device_id = reading["device_id"]
        start = time.perf_counter()
        with self._lock:
            self._expire_confirmations(self.clock())
            command = None
            if device_id not in self.pending and "soil_moisture" in reading:
                state = self.rule.state(device_id)
                previous = (state.is_open, state.changed_at)
                action = self.rule.evaluate(device_id, reading["soil_moisture"], reading["ts"])
                if action is not None:
                    command = self._register_command(reading, action, previous)
        self.metrics.processing.observe(time.perf_counter() - start)
        if command is not None:
            self._publish("cmd", device_id, command, command["msg_id"])
        self._submit_score(reading)

    def _register_command(self, reading: dict[str, Any], action: str, previous: tuple[bool, Optional[float]]) -> dict[str, Any]:
        now = self.clock()
        t_decision = to_ts(now)
        self.pending[reading["device_id"]] = Pending(
            msg_id=reading["msg_id"],
            action=action,
            t_sensor=reading["ts"],
            t_decision=t_decision,
            deadline=now + self.config.ack_timeout_s,
            previous_open=previous[0],
            previous_changed_at=previous[1],
        )
        self.metrics.pending.set(len(self.pending))
        self.metrics.commands.labels(action).inc()
        self.metrics.latency.observe(max(0.0, t_decision - reading["ts"]))
        return {"action": action, "ts": t_decision, "msg_id": reading["msg_id"]}

    def on_confirmation(self, topic: str, payload: bytes) -> None:
        metrics = self.metrics
        try:
            confirmation = self._parse("actuator", topic, payload)
        except InvalidMessage as exc:
            metrics.messages.labels("actuator", f"rejected_{exc.reason}").inc()
            return
        device_id = confirmation["device_id"]
        if not self.config.device_filter.allows(device_id):
            metrics.messages.labels("actuator", "filtered").inc()
            return
        if self.sync is not None:
            self.sync.set_actuator(device_id, confirmation["action"], confirmation["ts"])
        with self._lock:
            self._expire_confirmations(self.clock())
            pending = self.pending.get(device_id)
            if pending is None or pending.action != confirmation["action"] or pending.msg_id != confirmation["msg_id"]:
                result = "duplicate" if self.confirmed.seen((device_id, confirmation["msg_id"])) else "unmatched"
                if result == "unmatched":
                    self.confirmed.forget((device_id, confirmation["msg_id"]))
                    if pending is None:
                        self._follow_device_state(device_id, confirmation)
                metrics.messages.labels("actuator", result).inc()
                return
            del self.pending[device_id]
            self.confirmed.seen((device_id, confirmation["msg_id"]))
            metrics.pending.set(len(self.pending))
        metrics.messages.labels("actuator", "ok").inc()
        self._publish_result(pending, confirmation["ts"], device_id)

    def _follow_device_state(self, device_id: str, confirmation: dict) -> None:
        state = self.rule.state(device_id)
        if state.changed_at is None or confirmation["ts"] >= state.changed_at:
            self.rule.restore(device_id, confirmation["action"] == "open", confirmation["ts"])

    def _publish_result(self, pending: Pending, t_actuator: float, device_id: str) -> None:
        self.metrics.end_to_end.observe(max(0.0, t_actuator - pending.t_sensor))
        devices = self.config.experiment_devices or max(1, len(self.rule.states))
        self.metrics.results.inc()
        result = {
            "msg_id": pending.msg_id,
            "arch": self.config.placement,
            "profile": self.config.profile,
            "devices": devices,
            "t_sensor": pending.t_sensor,
            "t_decision": pending.t_decision,
            "t_actuator": t_actuator,
        }
        self._publish("results", self.config.placement, result, pending.msg_id)
        if self.sync is not None:
            self._publish_sync(sync_messages.result_event(self.config.node_id, self.config.placement, device_id, result, pending.action))

    def _expire_confirmations(self, now: float) -> None:
        expired = [device for device, pending in self.pending.items() if pending.deadline <= now]
        for device in expired:
            pending = self.pending.pop(device)
            self.rule.restore(device, pending.previous_open, pending.previous_changed_at)
            self.metrics.ack_timeouts.inc()
            log.warning("no confirmation from %s for %s (%s)", device, pending.action, pending.msg_id)
        if expired:
            self.metrics.pending.set(len(self.pending))

    def _submit_score(self, reading: dict[str, Any]) -> None:
        if self.scorer is not None:
            if not self.scorer.submit(reading):
                self.metrics.dropped_scores.inc()
            return
        if self.detector is None:
            return
        if self.anomaly_inline:
            self._score(reading)
            return
        try:
            self._scores.put_nowait(reading)
        except queue.Full:
            self.metrics.dropped_scores.inc()

    def _score_loop(self) -> None:
        while True:
            reading = self._scores.get()
            if reading is None:
                return
            try:
                self._score(reading)
            except Exception:
                log.exception("anomaly scoring failed")

    def _score(self, reading: dict[str, Any]) -> None:
        result = self.detector.score(reading["device_id"], reading.get("soil_moisture"), reading.get("temp_c"), reading.get("humidity"), reading.get("soil_temp_c"))
        if result is None:
            self.metrics.messages.labels("anomaly", "no_model").inc()
            return
        self._publish_score(reading, result.score, result.is_anomaly, result.infer_s)

    def _on_outcome(self, outcome: Outcome) -> None:
        for seconds in outcome.trainings:
            self.metrics.training.observe(seconds)
        if outcome.score is None:
            self.metrics.messages.labels("anomaly", "no_model").inc()
            return
        self._publish_score(outcome.reading, outcome.score.score, outcome.score.is_anomaly, outcome.score.infer_s)

    def _on_scorer_failure(self, reason: str) -> None:
        log.error("%s", reason)
        self.fatal = reason

    def _publish_score(self, reading: dict[str, Any], score: float, is_anomaly: bool, infer_s: float) -> None:
        self.metrics.inference.observe(infer_s)
        if is_anomaly:
            self.metrics.anomalies.inc()
        anomaly = {
            "device_id": reading["device_id"],
            "arch": self.config.placement,
            "ts": to_ts(self.clock()),
            "score": max(-1.0, min(1.0, score)),
            "is_anomaly": is_anomaly,
            "msg_id": reading["msg_id"],
        }
        self._publish("anomaly", reading["device_id"], anomaly, reading["msg_id"])
        if self.sync is not None and is_anomaly:
            self.sync.add_anomaly(reading["device_id"], self.clock())
            self._publish_sync(sync_messages.anomaly_event(self.config.node_id, anomaly, reading["ts"]))

    def _parse(self, kind: str, topic: str, payload: bytes) -> dict[str, Any]:
        _, device_id = schema.split_topic(topic, "agri")
        message = schema.parse(kind, payload)
        if message["device_id"] != device_id:
            raise InvalidMessage("id_mismatch")
        return message

    def _publish_sync(self, message: dict[str, Any]) -> None:
        kind = message["kind"]
        result = self.publisher.publish(sync_messages.topic(kind, message["device_id"]), sync_messages.encode(message), 1, message["sync_id"])
        self.sync_metrics.produced.labels(kind).inc()
        self.sync_metrics.handoff.labels(kind, result.outcome).inc()

    def _publish(self, kind: str, key: str, message: dict[str, Any], msg_id: str) -> None:
        result = self.publisher.publish(schema.topic_for(kind, key), schema.encode(kind, message), 1, msg_id)
        self.metrics.outputs.labels(kind, result.outcome).inc()
