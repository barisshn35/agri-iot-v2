from __future__ import annotations

import logging
import ssl
import threading
from typing import Callable

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from .config import RECONNECT_MAX_S, RECONNECT_MIN_S, MqttSettings

log = logging.getLogger("agri.mqtt")

AckCallback = Callable[[], None]
MessageHandler = Callable[[str, bytes], None]
ConnectionListener = Callable[[bool], None]

MAX_INFLIGHT = 1000
MAX_QUEUED = 20_000


class BrokerClient:
    def __init__(self) -> None:
        self._listeners: list[ConnectionListener] = []

    def add_connection_listener(self, listener: ConnectionListener) -> None:
        self._listeners.append(listener)

    def _notify(self, connected: bool) -> None:
        for listener in list(self._listeners):
            listener(connected)

    def is_connected(self) -> bool:
        raise NotImplementedError

    def publish(self, topic: str, payload: bytes, qos: int = 1, on_ack: AckCallback | None = None) -> bool:
        raise NotImplementedError

    def subscribe(self, topic_filter: str, qos: int, handler: MessageHandler) -> None:
        raise NotImplementedError

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class MqttClient(BrokerClient):
    def __init__(self, settings: MqttSettings, paho_factory: Callable[..., mqtt.Client] = mqtt.Client):
        super().__init__()
        self.settings = settings
        self.client = paho_factory(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id=settings.client_id,
            clean_session=settings.clean_session,
        )
        if settings.user:
            self.client.username_pw_set(settings.user, settings.password)
        if settings.tls:
            context = ssl.create_default_context(cafile=settings.ca_file) if settings.ca_file else ssl.create_default_context()
            self.client.tls_set_context(context)
        self.client.reconnect_delay_set(min_delay=RECONNECT_MIN_S, max_delay=RECONNECT_MAX_S)
        self.client.max_inflight_messages_set(MAX_INFLIGHT)
        self.client.max_queued_messages_set(MAX_QUEUED)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_publish = self._on_publish
        self.client.on_message = self._on_message
        self._connected = False
        self._lock = threading.Lock()
        self._pending: dict[int, AckCallback] = {}
        self._early: set[int] = set()
        self._subscriptions: dict[str, tuple[int, MessageHandler]] = {}

    def start(self) -> None:
        self.client.connect_async(self.settings.host, self.settings.port, keepalive=self.settings.keepalive_s)
        self.client.loop_start()

    def stop(self) -> None:
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()

    def is_connected(self) -> bool:
        return self._connected

    def publish(self, topic: str, payload: bytes, qos: int = 1, on_ack: AckCallback | None = None) -> bool:
        if not self._connected:
            return False
        info = self.client.publish(topic, payload, qos=qos)
        accepted = info.rc == mqtt.MQTT_ERR_SUCCESS or (info.rc == mqtt.MQTT_ERR_NO_CONN and qos > 0)
        if not accepted:
            return False
        callback = on_ack or _noop
        with self._lock:
            acked = info.mid in self._early
            if acked:
                self._early.discard(info.mid)
            else:
                self._pending[info.mid] = callback
        if acked:
            callback()
        return True

    def subscribe(self, topic_filter: str, qos: int, handler: MessageHandler) -> None:
        self._subscriptions[topic_filter] = (qos, handler)
        if self._connected:
            self.client.subscribe(topic_filter, qos)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            log.warning("connect refused by %s:%s: %s", self.settings.host, self.settings.port, reason_code)
            return
        for topic_filter, (qos, _) in self._subscriptions.items():
            client.subscribe(topic_filter, qos)
        self._connected = True
        log.info("connected to %s:%s as %s", self.settings.host, self.settings.port, self.settings.client_id)
        self._notify(True)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self._connected = False
        log.warning("disconnected from %s:%s: %s", self.settings.host, self.settings.port, reason_code)
        self._notify(False)

    def _on_publish(self, client, userdata, mid, reason_code=None, properties=None) -> None:
        with self._lock:
            callback = self._pending.pop(mid, None)
            if callback is None:
                self._early.add(mid)
        if callback is not None:
            callback()

    def _on_message(self, client, userdata, message) -> None:
        for topic_filter, (_, handler) in list(self._subscriptions.items()):
            if mqtt.topic_matches_sub(topic_filter, message.topic):
                try:
                    handler(message.topic, bytes(message.payload))
                except Exception:
                    log.exception("handler failed for %s", message.topic)


def _noop() -> None:
    pass
