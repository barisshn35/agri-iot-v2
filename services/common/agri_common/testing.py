from __future__ import annotations

import json
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from paho.mqtt.client import topic_matches_sub

from .mqtt import AckCallback, BrokerClient, MessageHandler

START_WALL = 1_760_000_000.0


class FakeClock:
    def __init__(self, start_wall: float = START_WALL):
        self.start_wall = start_wall
        self.elapsed = 0.0

    def __call__(self) -> float:
        return self.start_wall + self.elapsed

    def wall(self) -> float:
        return self()

    def now(self) -> float:
        return self.elapsed

    def advance(self, seconds: float) -> float:
        self.elapsed += seconds
        return self()


@dataclass(frozen=True)
class Message:
    topic: str
    payload: bytes
    qos: int
    sender: str
    dup: bool = False

    def json(self) -> Any:
        return json.loads(self.payload)


@dataclass
class _Outgoing:
    topic: str
    payload: bytes
    qos: int
    on_ack: AckCallback | None


class FakeBroker:
    def __init__(self, name: str = "broker"):
        self.name = name
        self.log: list[Message] = []
        self.sessions: dict[str, FakeClient] = {}
        self._duplicate_filters: dict[str, int] = {}
        self._queue: deque[Message] = deque()
        self._lock = threading.RLock()
        self._pumping = False

    def client(self, client_id: str, clean_session: bool = False, connected: bool = True) -> "FakeClient":
        with self._lock:
            existing = self.sessions.get(client_id)
            if existing is not None and existing.connected:
                existing.drop()
            client = FakeClient(self, client_id, clean_session)
            if existing is not None and not clean_session and not existing.clean_session:
                client.offline = existing.offline
                client.filters = existing.filters
            self.sessions[client_id] = client
        if connected:
            client.reconnect()
        return client

    def duplicate(self, topic_filter: str = "#", copies: int = 1) -> None:
        self._duplicate_filters[topic_filter] = copies

    def inject(self, topic: str, payload: bytes | str | dict, qos: int = 1, sender: str = "test") -> None:
        if isinstance(payload, dict):
            payload = json.dumps(payload)
        if isinstance(payload, str):
            payload = payload.encode()
        self.receive(Message(topic, payload, qos, sender))

    def receive(self, message: Message) -> None:
        with self._lock:
            self.log.append(message)
            self._queue.append(message)
            if self._pumping:
                return
            self._pumping = True
        self._pump()

    def _pump(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._pumping = False
                    return
                message = self._queue.popleft()
                clients = list(self.sessions.values())
            copies = 1 + max(
                (n for f, n in self._duplicate_filters.items() if topic_matches_sub(f, message.topic)), default=0
            )
            for client in clients:
                client.offer(message, copies)

    def messages(self, topic_filter: str = "#", sender: str | None = None) -> list[Message]:
        with self._lock:
            return [m for m in self.log if topic_matches_sub(topic_filter, m.topic) and (sender is None or m.sender == sender)]

    def payloads(self, topic_filter: str = "#", sender: str | None = None) -> list[Any]:
        return [m.json() for m in self.messages(topic_filter, sender)]


class FakeClient(BrokerClient):
    def __init__(self, broker: FakeBroker, client_id: str, clean_session: bool = False):
        super().__init__()
        self.broker = broker
        self.client_id = client_id
        self.clean_session = clean_session
        self.connected = False
        self.blackholed = False
        self.started = False
        self.filters: dict[str, int] = {}
        self.handlers: dict[str, MessageHandler] = {}
        self.offline: deque[Message] = deque()
        self.unacked: list[_Outgoing] = []
        self.lost_pubacks = 0
        self.received: list[Message] = []

    def start(self) -> None:
        self.started = True
        self._flush_offline()

    def stop(self) -> None:
        self.started = False
        self.drop()

    def is_connected(self) -> bool:
        return self.connected

    def publish(self, topic: str, payload: bytes, qos: int = 1, on_ack: AckCallback | None = None) -> bool:
        if not self.connected:
            return False
        outgoing = _Outgoing(topic, bytes(payload), qos, on_ack)
        if self.blackholed:
            if qos > 0:
                self.unacked.append(outgoing)
            return True
        self._transmit(outgoing)
        return True

    def subscribe(self, topic_filter: str, qos: int, handler: MessageHandler) -> None:
        self.handlers[topic_filter] = handler
        self.filters[topic_filter] = qos

    def lose_next_pubacks(self, count: int = 1) -> None:
        self.lost_pubacks += count

    def set_blackhole(self, enabled: bool) -> None:
        self.blackholed = enabled

    def drop(self) -> None:
        if not self.connected:
            return
        self.connected = False
        self.blackholed = False
        if self.clean_session:
            self.filters = {}
            self.offline.clear()
        self._notify(False)

    def reconnect(self) -> None:
        if self.connected:
            return
        self.connected = True
        for topic_filter in self.handlers:
            self.filters.setdefault(topic_filter, 1)
        self._notify(True)
        pending, self.unacked = self.unacked, []
        for outgoing in pending:
            self._transmit(outgoing, dup=True)
        self._flush_offline()

    def offer(self, message: Message, copies: int = 1) -> None:
        qos = max((q for f, q in self.filters.items() if topic_matches_sub(f, message.topic)), default=None)
        if qos is None:
            return
        if not self.connected or self.blackholed:
            if not self.clean_session and min(qos, message.qos) > 0:
                self.offline.append(message)
            return
        for _ in range(copies):
            self._deliver(message)

    def _flush_offline(self) -> None:
        while self.offline and self.handlers and self.connected:
            self._deliver(self.offline.popleft())

    def _transmit(self, outgoing: _Outgoing, dup: bool = False) -> None:
        self.broker.receive(Message(outgoing.topic, outgoing.payload, outgoing.qos, self.client_id, dup))
        if outgoing.qos > 0 and self.lost_pubacks > 0:
            self.lost_pubacks -= 1
            self.unacked.append(outgoing)
            return
        if outgoing.on_ack is not None:
            outgoing.on_ack()

    def _deliver(self, message: Message) -> None:
        self.received.append(message)
        for topic_filter, handler in list(self.handlers.items()):
            if topic_matches_sub(topic_filter, message.topic):
                handler(message.topic, message.payload)


def client_factory(brokers: dict[str, FakeBroker]) -> Callable[..., FakeClient]:
    def build(settings) -> FakeClient:
        return brokers[settings.host].client(settings.client_id, settings.clean_session)

    return build
