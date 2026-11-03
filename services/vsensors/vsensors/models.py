from __future__ import annotations

import math
import random

from .datasets import Series

MAX_OPEN_SIM_S = 3600.0
NOISE = {"soil": 0.3, "temp": 0.15, "hum": 1.0}


def _hour(sim_start_hour: float, sim_t: float) -> float:
    return (sim_start_hour + sim_t / 3600.0) % 24.0


def _diurnal(h: float) -> float:
    return math.sin(2.0 * math.pi * (h - 9.0) / 24.0)


class SyntheticModel:
    def __init__(self, params: random.Random, noise: random.Random, sim_start_hour: float = 6.0):
        self.noise = noise
        self.sim_start_hour = sim_start_hour
        self.t_mean = params.uniform(18.0, 24.0)
        self.t_amp = params.uniform(5.0, 8.0)
        self.rh_mean = params.uniform(55.0, 70.0)
        self.rh_amp = params.uniform(12.0, 20.0)
        self.wilting = params.uniform(10.0, 15.0)
        self.saturation = params.uniform(52.0, 58.0)
        self.k_dry = params.uniform(0.03, 0.05)
        self.k_wet = params.uniform(3.0, 5.0)
        self.soil = params.uniform(30.0, 45.0)
        self.weather = params.gauss(0.0, 1.0)
        self.last_t = 0.0
        self.valve_open = False
        self.open_since = 0.0
        self.events: list[tuple[float, bool]] = []
        self.commands = 0

    def command(self, action: str, sim_t: float) -> None:
        self.commands += 1
        at = max(sim_t, self.last_t)
        self.events.append((at, action == "open"))
        self.events.sort(key=lambda e: e[0])

    def _air_temp(self, h: float) -> float:
        return self.t_mean + self.t_amp * _diurnal(h) + self.weather

    def _integrate(self, a: float, b: float) -> None:
        while b - a > 900.0:
            self._integrate_once(a, a + 900.0)
            a += 900.0
        self._integrate_once(a, b)

    def _integrate_once(self, a: float, b: float) -> None:
        dt_h = (b - a) / 3600.0
        if dt_h <= 0:
            return
        h = _hour(self.sim_start_hour, (a + b) / 2.0)
        et = 0.25 + 0.75 * max(0.0, math.sin(math.pi * (h - 6.0) / 12.0))
        tf = max(0.3, 1.0 + 0.03 * (self._air_temp(h) - 20.0))
        self.soil = self.wilting + (self.soil - self.wilting) * math.exp(-self.k_dry * et * tf * dt_h)
        if self.valve_open:
            self.soil = self.saturation - (self.saturation - self.soil) * math.exp(-self.k_wet * dt_h)

    def _advance(self, t: float) -> None:
        cur = self.last_t
        while cur < t:
            nxt, kind = t, "end"
            if self.events and self.events[0][0] < nxt:
                nxt, kind = self.events[0][0], "event"
            if self.valve_open and self.open_since + MAX_OPEN_SIM_S < nxt:
                nxt, kind = self.open_since + MAX_OPEN_SIM_S, "auto_close"
            self._integrate(cur, nxt)
            cur = nxt
            if kind == "auto_close":
                self.valve_open = False
            elif kind == "event":
                _, opened = self.events.pop(0)
                if opened and not self.valve_open:
                    self.open_since = cur
                self.valve_open = opened
        while self.events and self.events[0][0] <= t:
            _, opened = self.events.pop(0)
            if opened and not self.valve_open:
                self.open_since = t
            self.valve_open = opened
        self.last_t = max(self.last_t, t)

    def step(self, sim_t: float) -> tuple[float, float, float]:
        dt_h = max(0.0, sim_t - self.last_t) / 3600.0
        self._advance(sim_t)
        if dt_h > 0:
            tau, sd = 6.0, 1.5
            decay = math.exp(-dt_h / tau)
            self.weather = self.weather * decay + sd * math.sqrt(1 - decay * decay) * self.noise.gauss(0, 1)
        h = _hour(self.sim_start_hour, sim_t)
        temp = self._air_temp(h)
        hum = self.rh_mean - self.rh_amp * _diurnal(h) - 1.5 * self.weather
        n = self.noise
        return (self.soil + n.gauss(0, NOISE["soil"]),
                temp + n.gauss(0, NOISE["temp"]),
                hum + n.gauss(0, NOISE["hum"]))


class SeriesModel:
    def __init__(self, series: Series, params: random.Random, noise: random.Random, offset: float | None = None):
        self.series = series
        self.noise = noise
        self.offset = params.uniform(0.0, series.span) if offset is None else offset
        self.bias = (params.uniform(-2.0, 2.0), params.uniform(-0.5, 0.5), params.uniform(-2.0, 2.0))
        self.commands = 0
        self.valve_open = False

    def command(self, action: str, sim_t: float) -> None:
        self.commands += 1
        self.valve_open = action == "open"

    def step(self, sim_t: float) -> tuple[float, float, float]:
        soil, temp, hum = self.series.at(self.offset + sim_t)
        n = self.noise
        return (soil + self.bias[0] + n.gauss(0, 0.2),
                temp + self.bias[1] + n.gauss(0, 0.1),
                hum + self.bias[2] + n.gauss(0, 0.5))


def rng(seed: int, device_id: str, stream: str) -> random.Random:
    return random.Random(f"{seed}:{device_id}:{stream}")


def build_model(mode: str, seed: int, device_id: str, sim_start_hour: float, series: Series | None):
    params, noise = rng(seed, device_id, "params"), rng(seed, device_id, "noise")
    if mode == "synthetic":
        return SyntheticModel(params, noise, sim_start_hour)
    if series is None:
        raise ValueError(f"MODE={mode} needs a data series")
    return SeriesModel(series, params, noise)
