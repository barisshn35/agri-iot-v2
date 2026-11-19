from __future__ import annotations

import logging
from typing import Callable

from agri_common import sync as sync_messages
from agri_common.dedup import DedupCache
from agri_common.mqtt import BrokerClient
from agri_common.schema import InvalidMessage
from prometheus_client import CollectorRegistry, Counter, Gauge
from sfqueue import LOST, StoreAndForward

from .config import Config

log = logging.getLogger("gateway.sync")


class SyncForwarder:
    def __init__(self, config: Config, device: BrokerClient, upstream: BrokerClient, clock: Callable[[], float], registry: CollectorRegistry):
        self.config = config
        self.device = device
        self.upstream = upstream
        self.dedup = DedupCache(config.dedup_size)
        r = registry
        Gauge("sync_info", "Upstream sync settings of this service, value 1", ["role", "upstream_sync", "summary_s"], registry=r).labels(
            "forwarder", "on", "-"
        ).set(1)
        self.received = Counter("sync_received_messages", "Sync messages received from the local broker", ["kind"], registry=r)
        self.invalid = Counter("sync_invalid_messages", "Sync messages rejected", ["reason"], registry=r)
        self.duplicates = Counter("sync_deduplicated_messages", "Repeated sync deliveries dropped", ["kind"], registry=r)
        self.forwarded = Counter("sync_forwarded_messages", "Sync messages handed to the upstream queue by outcome", ["kind", "outcome"], registry=r)
        self.publisher = StoreAndForward(upstream, config.sync_sf, clock=clock, registry=r, metric_prefix="sync", status=False)

    def subscribe(self) -> None:
        for topic_filter in sync_messages.TOPIC_FILTERS:
            self.device.subscribe(topic_filter, 1, self.on_message)

    def start(self, run_loop: bool = True) -> None:
        self.publisher.start(run_loop=run_loop)
        log.info("forwarding %s to %s:%d, queue %s", ",".join(sync_messages.TOPIC_FILTERS), self.config.sync_upstream.host,
                 self.config.sync_upstream.port, "on" if self.config.sync_sf.enabled else "off")

    def stop(self) -> None:
        self.publisher.stop()

    def on_message(self, topic: str, payload: bytes) -> None:
        try:
            kind, device_id = sync_messages.split_topic(topic)
            self.received.labels(kind).inc()
            message = sync_messages.parse(kind, device_id, payload, self.config.max_payload_bytes * 2)
        except InvalidMessage as exc:
            self.invalid.labels(exc.reason).inc()
            return
        sync_id = message["sync_id"]
        if self.dedup.seen(sync_id):
            self.duplicates.labels(kind).inc()
            return
        result = self.publisher.publish(topic, payload, 1, sync_id)
        if result.outcome == LOST:
            self.dedup.forget(sync_id)
        self.forwarded.labels(kind, result.outcome).inc()
