from __future__ import annotations

import logging
import time
from typing import Callable

from agri_common.config import MqttSettings
from agri_common.mqtt import BrokerClient, MqttClient
from agri_common.schema import TOPIC_SEGMENT

from .config import BROKERS, Settings
from .ingest import Ingestor

log = logging.getLogger("agri.monitor.mqtt")

TOPICS = tuple(f"agri/{segment}/+" for segment in TOPIC_SEGMENT.values())
QOS = 1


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
        self.client.stop()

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
