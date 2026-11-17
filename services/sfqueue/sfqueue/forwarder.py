from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from functools import partial
from typing import Callable

from agri_common.mqtt import BrokerClient
from agri_common.schema import encode
from agri_common.timeutil import to_ts
from prometheus_client import CollectorRegistry

from .config import SFConfig
from .metrics import SFMetrics
from .ratelimit import TokenBucket
from .store import DurableQueue

log = logging.getLogger("sfqueue")

LOOP_INTERVAL_S = 0.05
SENT = "sent"
QUEUED = "queued"
LOST = "lost"


@dataclass(frozen=True)
class PublishResult:
    outcome: str
    dropped: int = 0


class StoreAndForward:
    def __init__(
        self,
        client: BrokerClient,
        config: SFConfig | None = None,
        clock: Callable[[], float] = time.time,
        registry: CollectorRegistry | None = None,
        metric_prefix: str = "sf",
        status: bool = True,
    ):
        self.cfg = cfg = config or SFConfig()
        self.client = client
        self.clock = clock
        self.status = status
        self.metrics = SFMetrics(registry, metric_prefix)
        self.queue: DurableQueue | None = DurableQueue(cfg.db_path, cfg.max_messages, cfg.sqlite_sync) if cfg.enabled else None
        now = clock()
        self._lock = threading.RLock()
        self._inflight: dict[int, float] = {}
        self._bucket = TokenBucket(cfg.drain_rate, cfg.drain_rate * LOOP_INTERVAL_S, now)
        self._online: bool | None = None
        self._drain_start: float | None = None
        self._next_status = now
        self._closed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.metrics.store_enabled.set(1 if cfg.enabled else 0)
        self.metrics.bind(lambda: self.queue_len, self.oldest_age)
        client.add_connection_listener(self._on_connection_change)
        with self._lock:
            self._update_online(now)

    @property
    def online(self) -> bool:
        return bool(self._online)

    @property
    def queue_len(self) -> int:
        return len(self.queue) if self.queue is not None else 0

    def oldest_age(self) -> float:
        if self.queue is None or self._closed:
            return 0.0
        ts = self.queue.oldest_ts()
        return max(0.0, self.clock() - ts) if ts is not None else 0.0

    def publish(self, topic: str, payload: bytes, qos: int = 1, msg_id: str = "") -> PublishResult:
        if self._closed:
            self.metrics.lost.inc()
            return PublishResult(LOST)
        now = self.clock()
        with self._lock:
            self._update_online(now)
            direct = self._online and self.queue_len == 0
        if direct and self.client.publish(topic, payload, qos):
            self.metrics.published_direct.inc()
            return PublishResult(SENT)
        if self.queue is None:
            self.metrics.lost.inc()
            return PublishResult(LOST)
        dropped = self.queue.put(topic, payload, qos, msg_id, now)
        if dropped:
            self.metrics.dropped.inc(dropped)
        self.metrics.published_queued.inc()
        return PublishResult(QUEUED, dropped)

    def tick(self, now: float | None = None) -> int:
        now = self.clock() if now is None else now
        sent = self.drain_once(now)
        self._finish_drain(now)
        if self.status and now >= self._next_status and self.publish_status(now):
            self._next_status = now + self.cfg.status_interval_s
        return sent

    def drain_once(self, now: float | None = None) -> int:
        if self.queue is None:
            return 0
        now = self.clock() if now is None else now
        with self._lock:
            self._update_online(now)
            if not self._online or not self.queue_len:
                return 0
            for row_id, sent_at in list(self._inflight.items()):
                if now - sent_at > self.cfg.inflight_timeout_s:
                    del self._inflight[row_id]
            slots = min(self.cfg.max_inflight - len(self._inflight), self._bucket.available(now))
            if slots <= 0:
                return 0
            rows = self.queue.peek(slots, exclude=self._inflight.keys())
            for row in rows:
                self._inflight[row.id] = now
            self._bucket.consume(len(rows))
        sent = 0
        for index, row in enumerate(rows):
            if not self.client.publish(row.topic, row.payload, row.qos, on_ack=partial(self._on_drain_ack, row.id)):
                with self._lock:
                    for rest in rows[index:]:
                        self._inflight.pop(rest.id, None)
                break
            sent += 1
        return sent

    def publish_status(self, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        if not self.client.is_connected():
            return False
        body = {
            "node": self.cfg.node,
            "ts": to_ts(now),
            "wan_state": "up" if self._online else "down",
            "queue_len": self.queue_len,
        }
        return self.client.publish(f"agri/status/{self.cfg.node}", encode("status", body), 1)

    def start(self, run_loop: bool = True) -> None:
        self.client.start()
        if run_loop:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name=f"sf-{self.cfg.node}", daemon=True)
            self._thread.start()

    def stop(self, stop_client: bool = True) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if stop_client:
            self.client.stop()
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        if self.queue is not None:
            self.queue.close()

    def _run(self) -> None:
        while not self._stop.wait(LOOP_INTERVAL_S):
            try:
                self.tick()
            except Exception:
                log.exception("store-and-forward loop error")

    def _on_drain_ack(self, row_id: int) -> None:
        now = self.clock()
        with self._lock:
            self._inflight.pop(row_id, None)
            if self._closed:
                return
        if self.queue is not None and self.queue.delete(row_id):
            self.metrics.drained.inc()
        self._finish_drain(now)

    def _on_connection_change(self, connected: bool) -> None:
        with self._lock:
            self._update_online(self.clock())

    def _update_online(self, now: float) -> None:
        online = self.client.is_connected()
        if online == self._online:
            return
        self._online = online
        self.metrics.link_up.set(1 if online else 0)
        if not online:
            log.warning("link down (node=%s, queue_len=%d, enabled=%s)", self.cfg.node, self.queue_len, self.cfg.enabled)
            return
        log.info("link up (node=%s, queue_len=%d)", self.cfg.node, self.queue_len)
        for row_id in self._inflight:
            self._inflight[row_id] = now
        if self.queue_len:
            self._drain_start = now

    def _finish_drain(self, now: float) -> None:
        with self._lock:
            if self._drain_start is None or self.queue_len or not self._online or self._closed:
                return
            duration = now - self._drain_start
            self._drain_start = None
        self.metrics.drain_seconds.set(duration)
        self.metrics.drains.inc()
        log.info("drain complete in %.2f s (node=%s)", duration, self.cfg.node)
        if self.queue is not None:
            self.queue.compact()
