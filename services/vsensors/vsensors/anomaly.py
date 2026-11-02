from __future__ import annotations

import random
from dataclasses import dataclass

KINDS = ("spike", "stuck", "drift")
FIELDS = ("soil_moisture", "temp_c", "humidity")
STUCK_LEN = (5, 15)
DRIFT_LEN = (10, 30)
_SPIKE = {"soil_moisture": (20.0, 40.0), "temp_c": (10.0, 20.0), "humidity": (20.0, 40.0)}
_DRIFT = {"soil_moisture": (10.0, 25.0), "temp_c": (5.0, 10.0), "humidity": (10.0, 25.0)}
LABEL_COLUMNS = ("run_id", "device_id", "ts", "seq", "kind", "field", "episode")


def mean_length() -> float:
    return (1.0 + sum(STUCK_LEN) / 2.0 + sum(DRIFT_LEN) / 2.0) / len(KINDS)


def start_probability(rate: float) -> float:
    if rate <= 0:
        return 0.0
    length = mean_length()
    return rate / (length * (1.0 - rate) + rate)


@dataclass
class Label:
    kind: str
    field: str
    episode: int


@dataclass
class _Episode:
    kind: str
    field: str
    length: int
    position: int = 0
    value: float = 0.0
    number: int = 0


class AnomalyInjector:
    def __init__(self, rate: float, rnd: random.Random):
        self.probability = start_probability(rate)
        self.rnd = rnd
        self.active: _Episode | None = None
        self.episodes = 0

    def apply(self, values: tuple[float, float, float]) -> tuple[tuple[float, float, float], Label | None]:
        if self.probability <= 0:
            return values, None
        rnd = self.rnd
        if self.active is None:
            if rnd.random() >= self.probability:
                return values, None
            kind, field = rnd.choice(KINDS), rnd.choice(FIELDS)
            self.episodes += 1
            index = FIELDS.index(field)
            if kind == "spike":
                episode = _Episode(kind, field, 1, value=rnd.choice((-1, 1)) * rnd.uniform(*_SPIKE[field]))
            elif kind == "stuck":
                episode = _Episode(kind, field, rnd.randint(*STUCK_LEN), value=values[index])
            else:
                episode = _Episode(kind, field, rnd.randint(*DRIFT_LEN), value=rnd.choice((-1, 1)) * rnd.uniform(*_DRIFT[field]))
            episode.number = self.episodes
            self.active = episode
        episode = self.active
        index = FIELDS.index(episode.field)
        output = list(values)
        if episode.kind == "spike":
            output[index] += episode.value
        elif episode.kind == "stuck":
            output[index] = episode.value
        else:
            output[index] += episode.value * (episode.position + 1) / episode.length
        episode.position += 1
        if episode.position >= episode.length:
            self.active = None
        return (output[0], output[1], output[2]), Label(episode.kind, episode.field, episode.number)


class LabelWriter:
    def __init__(self, path: str, run_id: str, flush_every: int = 200):
        self.path = path
        self.run_id = run_id
        self.flush_every = flush_every
        self.rows = 0
        self._buffer: list[str] = []
        self._file = open(path, "w", encoding="utf-8", newline="") if path else None
        if self._file:
            self._file.write(",".join(LABEL_COLUMNS) + "\n")
            self._file.flush()

    def write(self, device_id: str, ts: float, seq: int, label: Label) -> None:
        self.rows += 1
        if not self._file:
            return
        self._buffer.append(f"{self.run_id},{device_id},{ts:.3f},{seq},{label.kind},{label.field},{label.episode}\n")
        if len(self._buffer) >= self.flush_every:
            self.flush()

    def flush(self) -> None:
        if self._file and self._buffer:
            self._file.write("".join(self._buffer))
            self._file.flush()
            self._buffer.clear()

    def close(self) -> None:
        self.flush()
        if self._file:
            self._file.close()
            self._file = None
