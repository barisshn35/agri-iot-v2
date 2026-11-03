from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np
from sklearn.ensemble import IsolationForest

from .config import AnomalyConfig

FEATURES = ("soil_moisture", "temp_c", "humidity", "soil_temp_c", "d_soil")


def feature_row(soil: Optional[float], temp: Optional[float], humidity: Optional[float], previous_soil: Optional[float], soil_temp: Optional[float] = None) -> list[float]:
    row = [value for value in (soil, temp, humidity, soil_temp) if value is not None]
    if soil is not None:
        row.append(0.0 if previous_soil is None else soil - previous_soil)
    return row


@dataclass
class AnomalyResult:
    score: float
    is_anomaly: bool
    infer_s: float


@dataclass
class DeviceWindow:
    rows: deque = field(default_factory=deque)
    fields: tuple[bool, bool, bool, bool] = (True, True, True, False)
    previous_soil: Optional[float] = None
    since_train: int = 0
    trainings: int = 0
    model: Optional[IsolationForest] = None


class AnomalyDetector:
    def __init__(self, config: AnomalyConfig | None = None, on_train: Callable[[float], None] | None = None):
        self.config = config or AnomalyConfig()
        self.devices: dict[str, DeviceWindow] = {}
        self.on_train = on_train

    def score(self, device_id: str, soil: Optional[float], temp: Optional[float], humidity: Optional[float], soil_temp: Optional[float] = None) -> Optional[AnomalyResult]:
        fields = (soil is not None, temp is not None, humidity is not None, soil_temp is not None)
        if not any(fields):
            return None
        window = self.devices.get(device_id)
        if window is None or window.fields != fields:
            window = self.devices[device_id] = DeviceWindow(rows=deque(maxlen=self.config.window), fields=fields)
        row = feature_row(soil, temp, humidity, window.previous_soil, soil_temp)
        window.previous_soil = soil
        result = None
        if window.model is not None:
            start = time.perf_counter()
            score = float(window.model.decision_function(np.asarray([row], dtype=float))[0])
            result = AnomalyResult(score=score, is_anomaly=score < 0, infer_s=time.perf_counter() - start)
        window.rows.append(row)
        window.since_train += 1
        due = window.since_train >= self.config.retrain_every if window.model is not None else True
        if len(window.rows) >= self.config.min_train and due:
            self._train(window)
        return result

    def _train(self, window: DeviceWindow) -> None:
        start = time.perf_counter()
        model = IsolationForest(
            n_estimators=self.config.n_estimators,
            contamination=self.config.contamination,
            random_state=self.config.seed,
        )
        model.fit(np.asarray(window.rows, dtype=float))
        window.model = model
        window.since_train = 0
        window.trainings += 1
        if self.on_train:
            self.on_train(time.perf_counter() - start)
