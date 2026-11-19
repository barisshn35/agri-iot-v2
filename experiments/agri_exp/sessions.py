from __future__ import annotations

import time
from dataclasses import replace
from typing import Any, Callable, Sequence

from agri_common.mqtt import BrokerClient, MqttClient
from agri_common.sync import forwarder_client_id

from . import prom
from .envconfig import Env

PROTOCOL = "MQTT 3.1.1"
CONNECT_WAIT_S = 10.0
CONNECT_POLL_S = 0.05
SYS_INTERVAL_S = 10.0
QUEUE_CHECK_ATTEMPTS = 12
QUEUE_CHECK_WAIT_S = 5.0
STORED = "broker_store_messages_count"
RETAINED = "broker_retained_messages_count"
DISCONNECTED = "broker_clients_disconnected"
BROKERS = ("fog", "cloud")


def client_ids(env: Env) -> list[str]:
    ids = [f"vsensors-{edge}" for edge in env.edges]
    for node in [*env.edges, "fog", "cloud"]:
        ids.extend((f"gateway-{node}", f"gateway-{node}-up", forwarder_client_id(node), f"decision-{node}"))
    ids.extend(f"orchestrator-{name}" for name in BROKERS if name in env.brokers)
    return ids


class SessionPurge:
    def __init__(
        self,
        env: Env,
        client_factory: Callable[[Any], BrokerClient] = MqttClient,
        connect_wait_s: float = CONNECT_WAIT_S,
        monotonic: Callable[[], float] = time.monotonic,
        pause: Callable[[float], None] = time.sleep,
    ):
        self.env = env
        self.client_factory = client_factory
        self.connect_wait_s = connect_wait_s
        self.monotonic = monotonic
        self.pause = pause

    def _clean_connect(self, settings) -> bool:
        client = self.client_factory(settings)
        client.start()
        deadline = self.monotonic() + self.connect_wait_s
        while not client.is_connected() and self.monotonic() < deadline:
            self.pause(CONNECT_POLL_S)
        connected = client.is_connected()
        try:
            client.stop()
        except Exception:
            connected = False
        return connected

    def purge(self) -> dict[str, Any]:
        ids = client_ids(self.env)
        record: dict[str, Any] = {"protocol": PROTOCOL, "clean_session": True, "client_ids": ids, "brokers": {}, "problems": []}
        for name in BROKERS:
            broker = self.env.brokers.get(name)
            if broker is None:
                continue
            base = broker.settings()
            failed: list[str] = []
            reachable = True
            for index, client_id in enumerate(ids):
                if not reachable or not self._clean_connect(replace(base, client_id=client_id, clean_session=True)):
                    failed.append(client_id)
                    reachable = reachable and index > 0
            record["brokers"][name] = {"address": f"{broker.host}:{broker.port}", "purged": len(ids) - len(failed), "failed": failed}
            if failed:
                record["problems"].append(f"{name}: no clean connection for {', '.join(failed)}")
        return record


def check_queues(prometheus: prom.Prometheus, since: float, now: Callable[[], float], sleep: Callable[[float], None], attempts: int = QUEUE_CHECK_ATTEMPTS, wait_s: float = QUEUE_CHECK_WAIT_S) -> dict[str, Any]:
    fresh_after = since + SYS_INTERVAL_S
    record: dict[str, Any] = {"fresh_after": fresh_after, "brokers": {}, "problems": [], "unverified": [], "warnings": []}
    selector = '{vm=~"' + "|".join(BROKERS) + '"}'
    for attempt in range(attempts):
        if attempt:
            sleep(wait_s)
        at = now()
        if at < fresh_after:
            sleep(fresh_after - at)
            at = now()
        values: dict[str, dict[str, float]] = {name: {} for name in BROKERS}
        for key, query in (("scraped_at", f"timestamp({STORED}{selector})"), ("stored", STORED + selector), ("retained", RETAINED + selector), ("disconnected", DISCONNECTED + selector)):
            for labels, value in prometheus.query(query, at):
                vm = labels.get("vm")
                if vm in values:
                    values[vm][key] = value
        ready = all(len(entry) == 4 and entry["scraped_at"] >= fresh_after for entry in values.values())
        if ready or attempt + 1 == attempts:
            break
    for name in BROKERS:
        entry = values[name]
        if len(entry) < 4 or entry["scraped_at"] < fresh_after:
            record["unverified"].append(f"{name}: no broker metrics scraped after the purge")
            record["brokers"][name] = entry
            continue
        queued = entry["stored"] - entry["retained"]
        record["brokers"][name] = {**entry, "queued": queued}
        if queued > 0:
            record["problems"].append(f"{name}: {queued:g} messages still stored besides the retained ones")
        if entry["disconnected"] > 0:
            record["warnings"].append(f"{name}: {entry['disconnected']:g} persistent sessions of other clients remain")
    return record


def plan_lines(env: Env) -> list[str]:
    ids = " ".join(client_ids(env))
    brokers = [env.brokers[name] for name in BROKERS if name in env.brokers]
    return [f"    [mqtt {broker.name} {broker.host}:{broker.port}] clean_session connect and disconnect: {ids}" for broker in brokers]
