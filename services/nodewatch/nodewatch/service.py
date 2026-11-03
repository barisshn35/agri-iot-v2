from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from agri_common import schema
from agri_common.mqtt import BrokerClient
from agri_common.timeutil import now_ts

from .config import Config
from .metrics import Metrics

log = logging.getLogger("agri.nodewatch")

HEARTBEAT_FILTER = "raw/agri/status/+"
RAW_PREFIX = "raw/agri"
EVENT_TOPIC = "agri/status/nodewatch"
NODE_NAME = "nodewatch"
NODE_LOST = "node_lost"
NODE_BACK = "node_back"
UNKNOWN = "unknown"
UP = "up"
LOST = "lost"
MAX_PENDING = 256


@dataclass
class Target:
    state: str
    last_seen: float


class Watcher:
    def __init__(
        self,
        config: Config,
        client: BrokerClient,
        metrics: Metrics | None = None,
        wall: Callable[[], float] = now_ts,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.config = config
        self.client = client
        self.metrics = metrics or Metrics()
        self.wall = wall
        self.monotonic = monotonic
        self._lock = threading.RLock()
        self._pending: deque[bytes] = deque(maxlen=MAX_PENDING)
        self._link_up = False
        started = monotonic()
        self.targets = {name: Target(UNKNOWN, started) for name in config.targets}
        for name in config.targets:
            self.metrics.node_up.labels(name).set(0)
            self.metrics.last_seen.labels(name).set(0)
            self.metrics.heartbeats.labels(name)
        self.metrics.link_up.set(0)

    def start(self) -> None:
        self.client.add_connection_listener(self.on_connection)
        self.client.subscribe(HEARTBEAT_FILTER, 1, self.on_status)
        self.client.start()

    def stop(self) -> None:
        self.client.stop()

    def on_connection(self, connected: bool) -> None:
        with self._lock:
            self._link_up = connected
            self.metrics.link_up.set(1 if connected else 0)
            if connected:
                moment = self.monotonic()
                for target in self.targets.values():
                    target.last_seen = moment
                self._flush()

    def on_status(self, topic: str, payload: bytes) -> None:
        try:
            _, key = schema.split_topic(topic, RAW_PREFIX)
            message = schema.parse("status", payload)
        except schema.InvalidMessage as error:
            self.metrics.ignored.labels(error.reason).inc()
            log.warning("ignored message on %s: %s", topic, error.reason)
            return
        if message["node"] != key:
            self.metrics.ignored.labels("node_mismatch").inc()
            return
        if "event" in message:
            self.metrics.ignored.labels("not_a_heartbeat").inc()
            return
        with self._lock:
            target = self.targets.get(key)
            if target is None:
                self.metrics.ignored.labels("unknown_node").inc()
                return
            previous = target.state
            target.state = UP
            target.last_seen = self.monotonic()
            self.metrics.node_up.labels(key).set(1)
            self.metrics.last_seen.labels(key).set(self.wall())
            self.metrics.heartbeats.labels(key).inc()
            if previous == LOST:
                self._emit(NODE_BACK, key)

    def tick(self) -> None:
        with self._lock:
            if not self._link_up:
                return
            moment = self.monotonic()
            for name, target in self.targets.items():
                if target.state != LOST and moment - target.last_seen >= self.config.lost_after_s:
                    target.state = LOST
                    self.metrics.node_up.labels(name).set(0)
                    self._emit(NODE_LOST, name)
            self._flush()

    def _emit(self, event: str, target: str) -> None:
        log.info("%s %s", event, target)
        self.metrics.events.labels(event, target).inc()
        message = {
            "node": NODE_NAME,
            "ts": self.wall(),
            "wan_state": "up",
            "queue_len": len(self._pending),
            "event": event,
            "target": target,
        }
        self._pending.append(schema.encode("status", message))
        self._flush()

    def _flush(self) -> None:
        while self._pending:
            if not self.client.publish(EVENT_TOPIC, self._pending[0], 1):
                return
            self._pending.popleft()
