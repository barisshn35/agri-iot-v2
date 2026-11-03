from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from agri_common.config import MqttSettings
from agri_common.mqtt import BrokerClient, MqttClient
from agri_common.schema import TOPIC_SEGMENT

from .config import BROKERS, Settings
from .ingest import Ingestor
from .runstate import IDLE, RunState

log = logging.getLogger("agri.monitor.mqtt")

TOPICS = tuple(f"agri/{segment}/+" for segment in TOPIC_SEGMENT.values())
QOS = 1


def socket_open(client: BrokerClient) -> bool:
    paho = getattr(client, "client", None)
    if paho is not None and paho.socket() is not None:
        return True
    return client.is_connected()


class BrokerSubscription:
    def __init__(self, name: str, settings: MqttSettings, ingestor: Ingestor,
                 client_factory: Callable[[MqttSettings], BrokerClient] = MqttClient,
                 clock: Callable[[], float] = time.time):
        self.name = name
        self.ingestor = ingestor
        self.stats = ingestor.stats
        self.clock = clock
        self.client = client_factory(settings)
        self.client.add_connection_listener(self._on_connection)
        for topic_filter in TOPICS:
            self.client.subscribe(topic_filter, QOS, self._on_message)

    def start(self) -> None:
        self.stats.set_broker(self.name, enabled=True)
        self.client.start()

    def stop(self) -> None:
        try:
            self.client.stop()
        finally:
            self.stats.set_broker(self.name, enabled=False)
            self.stats.disconnected(self.name, self.clock())

    def is_open(self) -> bool:
        return socket_open(self.client)

    def _on_connection(self, connected: bool) -> None:
        if connected:
            self.stats.connected(self.name, self.clock())
            log.info("subscribed to %d topic filters on the %s broker", len(TOPICS), self.name)
        else:
            self.stats.disconnected(self.name, self.clock())

    def _on_message(self, topic: str, payload: bytes) -> None:
        self.ingestor.handle_message(topic, payload, self.name)


def build_subscriptions(settings: Settings, ingestor: Ingestor,
                        client_factory: Callable[[MqttSettings], BrokerClient] = MqttClient,
                        clock: Callable[[], float] = time.time) -> list[BrokerSubscription]:
    subscriptions = []
    for name in BROKERS:
        broker = settings.broker(name)
        if broker is not None:
            subscriptions.append(BrokerSubscription(name, broker, ingestor, client_factory, clock))
    return subscriptions


class BrokerGate:
    def __init__(self, settings: Settings, ingestor: Ingestor, run_state: RunState,
                 client_factory: Callable[[MqttSettings], BrokerClient] = MqttClient,
                 clock: Callable[[], float] = time.time):
        self.settings = settings
        self.ingestor = ingestor
        self.run_state = run_state
        self.client_factory = client_factory
        self.clock = clock
        self._lock = threading.RLock()
        self._active: list[BrokerSubscription] = []
        self._closing: list[BrokerSubscription] = []
        self.allowed = False

    def poll(self) -> dict[str, Any]:
        now = self.clock()
        current = self.run_state.current(now)
        self.run_state.track_outage(current, now)
        if current["phase"] == IDLE:
            self.open()
        else:
            self.close()
        return current

    def open(self) -> None:
        with self._lock:
            self.allowed = True
            if self._active:
                return
            self._reap()
            self._active = build_subscriptions(self.settings, self.ingestor, self.client_factory, self.clock)
            for subscription in self._active:
                subscription.start()

    def close(self) -> None:
        with self._lock:
            self.allowed = False
            stopping, self._active = self._active, []
            for subscription in stopping:
                try:
                    subscription.stop()
                except Exception:
                    log.exception("closing the %s broker connection failed", subscription.name)
                self._closing.append(subscription)
            self._reap()

    def _reap(self) -> None:
        self._closing = [subscription for subscription in self._closing if subscription.is_open()]

    def state(self) -> dict[str, Any]:
        with self._lock:
            self._reap()
            brokers = {name: False for name in BROKERS}
            for subscription in (*self._active, *self._closing):
                if subscription.is_open():
                    brokers[subscription.name] = True
            return {"connected": any(brokers.values()), "brokers": brokers}
