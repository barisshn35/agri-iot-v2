from __future__ import annotations

import logging
import time
from typing import Callable

from agri_common import schema
from agri_common.dedup import DedupCache
from agri_common.ids import edge_of_virtual_device
from agri_common.mqtt import BrokerClient
from agri_common.schema import InvalidMessage
from sfqueue import LOST, StoreAndForward

from .config import ANY_EDGE_PREFIX, RAW_ROOT, Config
from .metrics import Metrics
from .sync import SyncForwarder

log = logging.getLogger("gateway")

UPLINK_KINDS = ("sensor", "actuator", "power", "status")
CMD_FILTER = "agri/cmd/+"


class Gateway:
    def __init__(
        self,
        config: Config,
        device: BrokerClient,
        target: BrokerClient,
        clock: Callable[[], float] = time.time,
        sync_upstream: BrokerClient | None = None,
    ):
        self.config = config
        self.device = device
        self.target = target
        self.clock = clock
        self.metrics = Metrics(config.placement, config.publisher)
        self.publisher = StoreAndForward(target, config.sf, clock=clock, registry=self.metrics.registry)
        self.dedup = DedupCache(config.dedup_size)
        self.routes: dict[str, str] = {}
        self.metrics.bind_link("device", device.is_connected)
        self.metrics.bind_link("target", target.is_connected)
        self.sync: SyncForwarder | None = None
        if config.forwards_sync:
            if sync_upstream is None:
                raise ValueError("sync forwarding needs an upstream client")
            self.sync = SyncForwarder(config, device, sync_upstream, clock, self.metrics.registry)

    def start(self, run_loop: bool = True) -> None:
        if self.config.routes:
            for kind in UPLINK_KINDS:
                self.device.subscribe(f"{self.config.raw_prefix}/{schema.TOPIC_SEGMENT[kind]}/+", 1, self.on_device_message)
            self.target.subscribe(CMD_FILTER, 1, self.on_command)
        if self.sync is not None:
            self.sync.subscribe()
        self.publisher.start(run_loop=run_loop)
        if self.device is not self.target:
            self.device.start()
        if self.sync is not None:
            self.sync.start(run_loop=run_loop)
        if self.config.routes:
            log.info(
                "placement=%s node=%s publisher=%s raw_prefix=%s devices=%s",
                self.config.placement, self.config.node_id, self.config.publisher, self.config.raw_prefix,
                ",".join(self.config.device_filter.patterns),
            )
        else:
            log.info("placement=%s node=%s role=%s", self.config.placement, self.config.node_id, self.config.role)

    def tick(self) -> None:
        self.publisher.tick()
        if self.sync is not None:
            self.sync.publisher.tick()

    def stop(self) -> None:
        if self.sync is not None:
            self.sync.stop()
        self.publisher.stop()
        if self.device is not self.target:
            self.device.stop()

    def on_device_message(self, topic: str, payload: bytes) -> None:
        start = time.perf_counter()
        prefix = topic.rsplit("/", 2)[0]
        kind_label = "unknown"
        try:
            kind, key = schema.split_topic(topic, prefix)
            kind_label = kind
            self.metrics.received.labels(kind).inc()
            if kind not in UPLINK_KINDS:
                raise InvalidMessage("bad_topic")
            message = schema.parse(kind, payload, self.config.max_payload_bytes)
            if schema.message_key(kind, message) != key:
                raise InvalidMessage("id_mismatch")
            if message["ts"] > self.clock() + self.config.future_tolerance_s:
                raise InvalidMessage("future_ts")
        except InvalidMessage as exc:
            self.metrics.invalid.labels(kind_label, exc.reason).inc()
            log.debug("rejected %s: %s", kind_label, exc.reason)
            return
        if kind != "status":
            if not self.config.device_filter.allows(key):
                self.metrics.filtered.labels(kind).inc()
                return
            self.routes[key] = prefix
        msg_id = message.get("msg_id", "")
        dedup_key = (kind, key, msg_id)
        if msg_id and self.dedup.seen(dedup_key):
            self.metrics.duplicates.labels(kind).inc()
            return
        result = self.publisher.publish(schema.topic_for(kind, key), payload, 1, msg_id)
        if result.outcome == LOST and msg_id:
            self.dedup.forget(dedup_key)
        self.metrics.routed.labels(kind, result.outcome).inc()
        self.metrics.route_latency.observe(time.perf_counter() - start)

    def on_command(self, topic: str, payload: bytes) -> None:
        self.metrics.commands_received.inc()
        try:
            kind, device_id = schema.split_topic(topic, "agri")
            if kind != "cmd":
                raise InvalidMessage("bad_topic")
            command = schema.parse("cmd", payload, self.config.max_payload_bytes)
        except InvalidMessage as exc:
            self.metrics.commands_dropped.labels(exc.reason).inc()
            return
        if not self.config.device_filter.allows(device_id):
            self.metrics.commands_dropped.labels("filtered").inc()
            return
        prefix = self._prefix_of(device_id)
        if prefix is None:
            self.metrics.commands_dropped.labels("unknown_device").inc()
            return
        dedup_key = ("cmd", device_id, command["msg_id"])
        if self.dedup.seen(dedup_key):
            self.metrics.commands_dropped.labels("duplicate").inc()
            return
        if self.device.publish(schema.topic_for("cmd", device_id, prefix), payload, 1):
            self.metrics.commands_forwarded.inc()
        else:
            self.dedup.forget(dedup_key)
            self.metrics.commands_dropped.labels("device_link_down").inc()

    def _prefix_of(self, device_id: str) -> str | None:
        if self.config.raw_prefix != ANY_EDGE_PREFIX:
            return self.config.raw_prefix
        learned = self.routes.get(device_id)
        if learned is not None:
            return learned
        edge = edge_of_virtual_device(device_id)
        return f"{RAW_ROOT}/{edge}" if edge else None
