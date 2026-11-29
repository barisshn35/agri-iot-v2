#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT.parent / "services" / "common")]

from agri_common import schema
from app.config import CLOSE_ABOVE, OPEN_BELOW
from app.db import Database
from app.ingest import IngestStats, Ingestor

DECISION_MS = {"edge": (4, 14), "fog": (18, 45), "cloud": (70, 220)}
NET_MS = {"edge": (2, 8), "fog": (10, 30), "cloud": (60, 180)}
BROKER_OF = {"edge": "fog", "fog": "fog", "cloud": "cloud"}
RUN_ID = "dev"
FAULT_EVERY = 240
FAULT_LENGTH = 12


@dataclass
class Device:
    device_id: str
    arch: str
    source: str
    period: float
    soil: float = 50.0
    valve_open: bool = False
    next_t: float = 0.0
    seq: int = 0
    phase: float = field(default_factory=lambda: random.uniform(0, 6.28))


class Field:
    def __init__(self, seed: int, outage_every: int, outage_len: int):
        random.seed(seed)
        self.outage_every = outage_every
        self.outage_len = outage_len
        self.devices = [
            Device("vs-edge1-0001", "edge", "virtual", 5, soil=41),
            Device("vs-edge1-0002", "fog", "virtual", 5, soil=36),
            Device("vs-edge2-0001", "cloud", "virtual", 5, soil=33),
            Device("n1", "fog", "esp32", 5, soil=38),
            Device("n2", "fog", "esp32", 10, soil=52),
        ]
        self.queues = {"router": 0, "gateway-fog": 0, "decision-fog": 0, "n1": 0, "n2": 0, "hub": 0, "fieldfog": 0}
        self.next_status = 0.0
        self.next_power = 0.0
        self.power_seq = 0
        self.n2_lost = False

    def wan_down(self, t: float) -> bool:
        return self.outage_every > 0 and t % self.outage_every < self.outage_len

    def tls_on(self, t: float) -> bool:
        return int(t // 1200) % 2 == 1

    def step(self, t: float) -> list[tuple[str, dict, str]]:
        out: list[tuple[str, dict, str]] = []
        down = self.wan_down(t)
        for d in self.devices:
            if t < d.next_t:
                continue
            d.next_t = t + d.period
            self._reading(d, t, down, out)
        if t >= self.next_power:
            self.next_power = t + 5
            self._power(t, out)
        if t >= self.next_status:
            self.next_status = t + 5
            self._status(t, down, out)
        return out

    def _reading(self, d: Device, t: float, down: bool, out: list) -> None:
        d.seq += 1
        msg_id = f"{RUN_ID}.{d.device_id}.{d.seq}"
        d.soil += (-0.09 if not d.valve_open else 0.55) * (d.period / 5) + random.gauss(0, 0.08)
        d.soil = max(5.0, min(95.0, d.soil))
        anomaly = random.random() < 0.0015
        soil = d.soil
        if anomaly:
            soil = min(100.0, max(0.0, soil + random.choice([-1, 1]) * random.uniform(15, 25)))
        if d.arch == "cloud" and down:
            return
        ts = round(t, 3)
        reading = {
            "device_id": d.device_id, "arch": d.arch, "ts": ts, "soil_moisture": round(soil, 2),
            "temp_c": round(21 + 6 * math.sin(t / 7200 + d.phase) + random.gauss(0, 0.2), 2),
            "humidity": round(max(0, min(100, 55 - 12 * math.sin(t / 7200 + d.phase))), 2),
            "source": d.source, "msg_id": msg_id,
        }
        if d.device_id == "n1":
            del reading["temp_c"], reading["humidity"]
            reading["soil_moisture_30"] = round(min(100.0, d.soil + 6), 2)
            reading["soil_temp_c"] = round(17 + 2 * math.sin(t / 7200), 2)
            if d.seq % FAULT_EVERY < FAULT_LENGTH:
                del reading["soil_temp_c"]
                reading["sensor_faults"] = ["soil_temp_c"]
        if d.device_id == "n2":
            del reading["soil_moisture"]
            reading["pressure_hpa"] = round(1013 + 4 * math.sin(t / 9000), 1)
            reading["lux"] = round(max(0.0, 12000 * math.sin(t / 7200 + 1)), 0)
            reading["rain"] = round(max(0.0, 40 * math.sin(t / 5000)), 1)
            if d.seq % FAULT_EVERY < FAULT_LENGTH:
                del reading["lux"]
                reading["sensor_faults"] = ["lux"]
        broker = BROKER_OF[d.arch]
        out.append(("sensor", reading, broker))
        if "soil_moisture" not in reading:
            return
        score = random.uniform(-0.45, -0.25) if anomaly else random.uniform(-0.1, 0.12)
        out.append(("anomaly", {"device_id": d.device_id, "arch": d.arch, "ts": round(t + 0.05, 3),
                                "score": round(score, 4), "is_anomaly": anomaly, "msg_id": msg_id}, broker))
        action = None
        if not d.valve_open and d.soil < OPEN_BELOW:
            action = "open"
        elif d.valve_open and d.soil > CLOSE_ABOVE:
            action = "close"
        if action:
            self._decision(d, t, action, msg_id, broker, out)

    def _decision(self, d: Device, t: float, action: str, msg_id: str, broker: str, out: list) -> None:
        d.valve_open = action == "open"
        decision_ms = random.uniform(*DECISION_MS[d.arch])
        net = random.uniform(*NET_MS[d.arch])
        t_decision = t + (net / 2 + decision_ms) / 1000
        t_actuator = t_decision + net / 2000
        out.append(("cmd", {"action": action, "ts": round(t_decision, 3), "msg_id": msg_id, "_key": d.device_id}, broker))
        out.append(("actuator", {"device_id": d.device_id, "arch": d.arch, "ts": round(t_actuator, 3), "action": action,
                                 "reason": "threshold", "decision_ms": round(decision_ms, 2), "msg_id": msg_id}, broker))
        out.append(("results", {"msg_id": msg_id, "arch": d.arch, "profile": "rural", "devices": len(self.devices),
                                "t_sensor": round(t, 3), "t_decision": round(t_decision, 3),
                                "t_actuator": round(t_actuator, 3)}, broker))

    def _power(self, t: float, out: list) -> None:
        self.power_seq += 1
        tls = self.tls_on(t)
        voltage = round(random.gauss(4.98, 0.02), 3)
        power = max(10.0, (175 if tls else 150) + random.gauss(0, 6))
        out.append(("power", {"device_id": "n1", "ts": round(t, 3), "arch": "fog", "tls": tls,
                              "current_ma": round(power / voltage, 2), "voltage_v": voltage, "power_mw": round(power, 2),
                              "msg_id": f"{RUN_ID}.power.n1.{self.power_seq}"}, "fog"))

    def _status(self, t: float, down: bool, out: list) -> None:
        for node in self.queues:
            node_down = down and node in ("router", "gateway-fog")
            self.queues[node] = (self.queues[node] + random.randint(3, 8) if node_down
                                 else max(0, self.queues[node] - random.randint(15, 30)))
            status = {"node": node, "ts": round(t, 3), "wan_state": "down" if node_down else "up",
                      "queue_len": self.queues[node]}
            if node in ("n1", "n2"):
                status.update(uptime_s=round(t % 86400, 1), buffer_len=random.randint(0, 3),
                              wifi_rssi=random.randint(-72, -48))
            if node == "n2" and t % 3600 < 300:
                continue
            out.append(("status", status, "fog"))
        lost = t % 3600 < 300
        if lost != self.n2_lost:
            self.n2_lost = lost
            out.append(("status", {"node": "nodewatch", "ts": round(t + 0.001, 3), "wan_state": "up", "queue_len": 0,
                                   "event": "node_lost" if lost else "node_back", "target": "n2"}, "fog"))


def topic_of(kind: str, message: dict) -> str:
    if kind == "cmd":
        return schema.topic_for(kind, message.pop("_key"))
    if kind == "results":
        return schema.topic_for(kind, message["arch"])
    return schema.topic_for(kind, schema.message_key(kind, message))


def parse_duration(text: str) -> int:
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if text[-1] in units:
        return int(float(text[:-1]) * units[text[-1]])
    return int(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Feed the panel database with contract-valid fake field data")
    parser.add_argument("--db", default="monitor.db")
    parser.add_argument("--backfill", default="0s", help="history to generate first, for example 6h")
    parser.add_argument("--live", action="store_true", help="keep generating in real time")
    parser.add_argument("--outage-every", default="30m", help="WAN outage period, 0 means never")
    parser.add_argument("--outage-len", default="4m")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--step", type=float, default=1.0, help="seconds between generated moments in the backfill, for long histories")
    args = parser.parse_args(argv)

    fake = Field(args.seed, parse_duration(args.outage_every), parse_duration(args.outage_len))
    ingestor = Ingestor(Database(args.db), IngestStats(), 300)
    now = time.time()
    step = max(1.0, args.step)
    t = (now - parse_duration(args.backfill)) // step * step
    rejected = 0

    def emit(moment: float) -> None:
        nonlocal rejected
        for kind, message, broker in fake.step(moment):
            topic = topic_of(kind, message)
            code = ingestor.handle_message(topic, json.dumps(message).encode(), broker)
            if code not in ("ok", "duplicate"):
                rejected += 1
                print(f"rejected {topic}: {code}", file=sys.stderr)

    while t < now:
        emit(t)
        t += step
    print(f"backfill done, rejected {rejected}")
    while args.live:
        emit(time.time())
        time.sleep(1.0)
    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(main())
