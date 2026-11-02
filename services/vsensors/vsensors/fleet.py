from __future__ import annotations

import asyncio
import heapq
import itertools
import json
import logging
import random
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from agri_common import schema
from agri_common.ids import reading_msg_id, virtual_device_id
from agri_common.mqtt import BrokerClient
from agri_common.schema import InvalidMessage
from agri_common.timeutil import to_ts

from .anomaly import AnomalyInjector, KINDS, LabelWriter
from .config import Settings
from .datasets import Series
from .metrics import Metrics
from .models import build_model, rng

log = logging.getLogger("vsensors")

_PAYLOAD = (
    '{"device_id":"%s","arch":"%s","ts":%.3f,"soil_moisture":%.2f,'
    '"temp_c":%.2f,"humidity":%.2f,"source":"virtual","msg_id":"%s"}'
)
SOIL_RANGE = (0.0, 100.0)
TEMP_RANGE = (-50.0, 100.0)
HUMIDITY_RANGE = (0.0, 100.0)
RECENT_READINGS = 16
RECENT_COMMANDS = 16
MAX_BATCH = 2000
REASON = "threshold"


def _clamp(value: float, bounds: tuple[float, float]) -> float:
    return bounds[0] if value < bounds[0] else bounds[1] if value > bounds[1] else value


class RealClock:
    def now(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()


@dataclass(eq=False)
class Device:
    device_id: str
    topic: str
    model: Any
    injector: AnomalyInjector
    sched: random.Random
    period: float
    sim_offset: float
    t0: float
    tick: int = 0
    seq: int = 0
    due: float = 0.0
    recent_readings: OrderedDict = field(default_factory=OrderedDict)
    applied: OrderedDict = field(default_factory=OrderedDict)


class Fleet:
    def __init__(
        self,
        settings: Settings,
        client: BrokerClient,
        clock: Any = None,
        series: Series | None = None,
        metrics: Metrics | None = None,
    ):
        self.settings = settings
        self.client = client
        self.clock = clock or RealClock()
        self.series = series
        self.metrics = metrics or Metrics()
        self.labels = LabelWriter(settings.labels_path, settings.run_id)
        self.devices: list[Device] = []
        self.by_id: dict[str, Device] = {}
        self.heap: list[tuple[float, int, Device]] = []
        self.timers: list[tuple[float, int, Device, dict]] = []
        self._counter = itertools.count()
        self.started_at = 0.0
        self.end: float | None = None
        self._stop = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._wake: asyncio.Event | None = None

    def start(self) -> None:
        settings = self.settings
        self.client.subscribe(f"{settings.raw_prefix}/cmd/+", 1, self.on_command_message)
        self.client.start()
        self.started_at = self.clock.now()
        self.end = self.started_at + settings.duration_s if settings.duration_s > 0 else None
        for index in range(settings.devices):
            self._add(index)
        self.metrics.devices.set(len(self.devices))
        self.metrics.target_rate.set(len(self.devices) / settings.interval_s)

    def _add(self, index: int) -> None:
        settings = self.settings
        device_id = virtual_device_id(settings.edge_id, index + 1)
        sched = rng(settings.seed, device_id, "sched")
        period = settings.interval_s * (1.0 + sched.uniform(-settings.rate_skew, settings.rate_skew))
        phase = sched.uniform(0.0, settings.interval_s)
        device = Device(
            device_id=device_id,
            topic=schema.topic_for("sensor", device_id, settings.raw_prefix),
            model=build_model(settings.mode, settings.seed, device_id, settings.sim_start_hour, self.series),
            injector=AnomalyInjector(settings.anomaly_rate, rng(settings.seed, device_id, "anomaly")),
            sched=sched,
            period=period,
            sim_offset=phase,
            t0=self.started_at + phase,
        )
        device.due = device.t0
        self.devices.append(device)
        self.by_id[device_id] = device
        heapq.heappush(self.heap, (device.due, next(self._counter), device))

    def stop(self) -> None:
        self._stop.set()
        if self._loop is not None and self._wake is not None:
            self._loop.call_soon_threadsafe(self._wake.set)

    @property
    def finished(self) -> bool:
        return self._stop.is_set() or (self.end is not None and self.clock.now() >= self.end)

    def on_command_message(self, topic: str, payload: bytes) -> None:
        if self._loop is not None and threading.get_ident() != self._loop_thread:
            self._loop.call_soon_threadsafe(self.on_command, topic, bytes(payload))
        else:
            self.on_command(topic, payload)

    def on_command(self, topic: str, payload: bytes) -> None:
        try:
            kind, device_id = schema.split_topic(topic, self.settings.raw_prefix)
        except InvalidMessage:
            self.metrics.commands_ignored.inc()
            return
        device = self.by_id.get(device_id)
        if device is None or kind != "cmd":
            return
        try:
            command = schema.parse("cmd", payload)
        except InvalidMessage:
            self.metrics.commands_ignored.inc()
            return
        msg_id = command["msg_id"]
        if msg_id in device.applied:
            self.metrics.commands_duplicate.inc()
            confirmation = device.applied[msg_id]
            if confirmation is not None:
                self.client.publish(schema.topic_for("actuator", device_id, self.settings.raw_prefix), confirmation, 1)
            return
        device.applied[msg_id] = None
        if len(device.applied) > RECENT_COMMANDS:
            device.applied.popitem(last=False)
        self.metrics.commands.inc()
        delay = self.settings.ack_delay_ms / 1000.0
        if delay > 0:
            heapq.heappush(self.timers, (self.clock.now() + delay, next(self._counter), device, command))
            if self._loop is not None and self._wake is not None:
                self._wake.set()
        else:
            self._actuate(device, command)

    def _actuate(self, device: Device, command: dict) -> None:
        now = self.clock.now()
        device.model.command(command["action"], (now - self.started_at) * self.settings.time_scale)
        reading_ts = device.recent_readings.get(command["msg_id"])
        decision_ms = max(0.0, (command["ts"] - reading_ts) * 1000.0) if reading_ts is not None else 0.0
        confirmation = schema.encode(
            "actuator",
            {
                "device_id": device.device_id,
                "arch": self.settings.placement,
                "ts": to_ts(self.clock.wall()),
                "action": command["action"],
                "reason": REASON,
                "decision_ms": round(decision_ms, 3),
                "msg_id": command["msg_id"],
            },
        )
        device.applied[command["msg_id"]] = confirmation
        topic = schema.topic_for("actuator", device.device_id, self.settings.raw_prefix)
        if self.client.publish(topic, confirmation, 1):
            self.metrics.confirmations.inc()
        else:
            self.metrics.publish_errors.inc()

    def _emit(self, device: Device, due: float) -> None:
        settings, metrics = self.settings, self.metrics
        sim_t = (device.sim_offset + device.tick * device.period) * settings.time_scale
        values, label = device.injector.apply(device.model.step(sim_t))
        ts = to_ts(self.clock.wall())
        msg_id = reading_msg_id(settings.run_id, device.device_id, device.seq)
        payload = (
            _PAYLOAD
            % (
                device.device_id,
                settings.placement,
                ts,
                _clamp(values[0], SOIL_RANGE),
                _clamp(values[1], TEMP_RANGE),
                _clamp(values[2], HUMIDITY_RANGE),
                msg_id,
            )
        ).encode()
        device.recent_readings[msg_id] = ts
        if len(device.recent_readings) > RECENT_READINGS:
            device.recent_readings.popitem(last=False)
        if self.client.publish(device.topic, payload, 1):
            metrics.published.inc()
            metrics.bytes.inc(len(payload))
            if label is not None:
                metrics.anomalies.labels(label.kind).inc()
                self.labels.write(device.device_id, ts, device.seq, label)
        else:
            metrics.publish_errors.inc()
        device.seq += 1
        metrics.lag.observe(max(0.0, self.clock.now() - due))

    def _reschedule(self, device: Device, now: float) -> None:
        jitter = self.settings.jitter
        device.tick += 1
        base = device.t0 + device.tick * device.period
        if base < now - device.period:
            missed = int((now - device.period - base) / device.period) + 1
            device.tick += missed
            self.metrics.skipped.inc(missed)
            base = device.t0 + device.tick * device.period
        device.due = base + (device.sched.uniform(-jitter, jitter) * device.period if jitter else 0.0)
        heapq.heappush(self.heap, (device.due, next(self._counter), device))

    def run_timers(self) -> None:
        now = self.clock.now()
        while self.timers and self.timers[0][0] <= now:
            _, _, device, command = heapq.heappop(self.timers)
            self._actuate(device, command)

    def step(self) -> float:
        self.run_timers()
        now = self.clock.now()
        timers, heap = self.timers, self.heap
        count = 0
        while heap and heap[0][0] <= now and count < MAX_BATCH:
            due, _, device = heapq.heappop(heap)
            self._emit(device, due)
            self._reschedule(device, now)
            count += 1
        if count >= MAX_BATCH:
            return 0.0
        waits = [0.5]
        if heap:
            waits.append(heap[0][0] - now)
        if timers:
            waits.append(timers[0][0] - now)
        if self.end is not None:
            waits.append(self.end - now)
        return max(0.0, min(waits))

    def close(self) -> None:
        self.labels.close()
        self.client.stop()

    async def run(self) -> dict[str, Any]:
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._wake = asyncio.Event()
        self.start()
        try:
            while not self.finished:
                wait = self.step()
                if wait <= 0:
                    await asyncio.sleep(0)
                    continue
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.close()
        return self.summary()

    def summary(self) -> dict[str, Any]:
        value = self.metrics.value
        elapsed = max(1e-9, self.clock.now() - self.started_at)
        return {
            "run_id": self.settings.run_id,
            "devices": len(self.devices),
            "interval_s": self.settings.interval_s,
            "mode": self.settings.mode,
            "seed": self.settings.seed,
            "elapsed_s": round(elapsed, 3),
            "published": int(value("vs_messages_published_total")),
            "publish_errors": int(value("vs_publish_errors_total")),
            "skipped_ticks": int(value("vs_skipped_ticks_total")),
            "anomalies": {kind: int(value("vs_anomalies_injected_total", kind=kind)) for kind in KINDS},
            "labels_written": self.labels.rows,
            "commands": int(value("vs_commands_received_total")),
            "confirmations": int(value("vs_confirmations_published_total")),
        }
