from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from agri_common import sync as sync_messages
from agri_common.mqtt import BrokerClient, MqttClient

from .envconfig import Env

BASE_TOPICS = ("agri/results/+", "agri/actuator/+", "agri/anomaly/+", "agri/status/+")
SENSOR_TOPIC = "agri/sensors/+"
SYNC_BROKER = "cloud"
SYNC_TOPICS = tuple(sync_messages.TOPIC_FILTERS)


def topics_for(has_outage: bool) -> list[str]:
    return [*BASE_TOPICS, SENSOR_TOPIC] if has_outage else list(BASE_TOPICS)


def raw_file(run_dir: Path, broker: str) -> Path:
    return run_dir / f"mqtt_{broker}.jsonl"


def sync_topics() -> dict[str, list[str]]:
    return {SYNC_BROKER: list(SYNC_TOPICS)}


class Capture(Protocol):
    def start(self, run_dir: Path, topics: Sequence[str], broker_topics: Mapping[str, Sequence[str]] | None = None) -> None: ...

    def stop(self) -> dict[str, dict[str, Any]]: ...

    def set_listener(self, listener: Callable[[str, bytes, float], None] | None) -> None: ...


class BrokerCapture:
    def __init__(
        self,
        env: Env,
        client_factory: Callable[[Any], BrokerClient] = MqttClient,
        clock: Callable[[], float] = time.time,
        connect_wait_s: float = 15.0,
        log: Callable[[str], None] = print,
    ):
        self.env = env
        self.client_factory = client_factory
        self.clock = clock
        self.connect_wait_s = connect_wait_s
        self.log = log
        self._clients: dict[str, BrokerClient] = {}
        self._files: dict[str, Any] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._listener: Callable[[str, bytes, float], None] | None = None

    def set_listener(self, listener: Callable[[str, bytes, float], None] | None) -> None:
        self._listener = listener

    def _attach(self, name: str, run_dir: Path, topics: Sequence[str]) -> None:
        broker = self.env.brokers[name]
        stream = raw_file(run_dir, name).open("w", encoding="utf-8")
        status = {
            "address": f"{broker.host}:{broker.port}",
            "tls": broker.tls,
            "user": broker.user,
            "ever_connected": False,
            "connected_at_stop": False,
            "disconnects": 0,
            "messages": 0,
        }
        self._files[name] = stream
        self._status[name] = status

        def on_connection(connected: bool) -> None:
            with self._lock:
                if connected:
                    status["ever_connected"] = True
                else:
                    status["disconnects"] += 1

        def on_message(topic: str, payload: bytes) -> None:
            rx_ts = self.clock()
            line = json.dumps(
                {"rx_ts": round(rx_ts, 6), "topic": topic, "payload": payload.decode("utf-8", "replace")},
                separators=(",", ":"),
            )
            with self._lock:
                if not stream.closed:
                    stream.write(line + "\n")
                    status["messages"] += 1
            listener = self._listener
            if listener is not None:
                try:
                    listener(topic, payload, rx_ts)
                except Exception as error:
                    self.log(f"  warning: live listener failed: {error}")

        client = self.client_factory(broker.settings())
        client.add_connection_listener(on_connection)
        for topic in topics:
            client.subscribe(topic, 1, on_message)
        self._clients[name] = client
        client.start()

    def start(self, run_dir: Path, topics: Sequence[str], broker_topics: Mapping[str, Sequence[str]] | None = None) -> None:
        run_dir.mkdir(parents=True, exist_ok=True)
        extra = broker_topics or {}
        for name in self.env.brokers:
            self._attach(name, run_dir, [*topics, *extra.get(name, ())])
        deadline = time.monotonic() + self.connect_wait_s
        while time.monotonic() < deadline and not all(client.is_connected() for client in self._clients.values()):
            time.sleep(0.2)
        with self._lock:
            for name, client in self._clients.items():
                if client.is_connected():
                    self._status[name]["ever_connected"] = True
                else:
                    self.log(f"  warning: broker {name} ({self._status[name]['address']}) not connected yet")

    def stop(self) -> dict[str, dict[str, Any]]:
        for name, client in self._clients.items():
            connected = client.is_connected()
            try:
                client.stop()
            except Exception as error:
                self.log(f"  warning: broker {name} did not stop cleanly: {error}")
            with self._lock:
                self._status[name]["connected_at_stop"] = connected
                self._status[name]["ever_connected"] = self._status[name]["ever_connected"] or connected
        with self._lock:
            for stream in self._files.values():
                stream.close()
            status = {name: dict(values) for name, values in self._status.items()}
        self._clients = {}
        self._files = {}
        self._status = {}
        return status


class NullCapture:
    def __init__(self, env: Env, out: Callable[[str], None] = print):
        self.env = env
        self.out = out

    def start(self, run_dir: Path, topics: Sequence[str], broker_topics: Mapping[str, Sequence[str]] | None = None) -> None:
        extra = broker_topics or {}
        for name, broker in self.env.brokers.items():
            subscribed = [*topics, *extra.get(name, ())]
            self.out(f"    [mqtt {broker.name} {broker.host}:{broker.port} tls={broker.tls} user={broker.user}] subscribe {' '.join(subscribed)}")

    def stop(self) -> dict[str, dict[str, Any]]:
        return {}

    def set_listener(self, listener: Callable[[str, bytes, float], None] | None) -> None:
        pass
