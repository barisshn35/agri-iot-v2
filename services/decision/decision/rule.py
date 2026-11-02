from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .config import RuleConfig


@dataclass
class ValveState:
    is_open: bool = False
    changed_at: Optional[float] = None


class IrrigationRule:
    def __init__(self, config: RuleConfig | None = None):
        self.config = config or RuleConfig()
        self.states: dict[str, ValveState] = {}

    def state(self, device_id: str) -> ValveState:
        state = self.states.get(device_id)
        if state is None:
            state = self.states[device_id] = ValveState()
        return state

    def evaluate(self, device_id: str, soil_moisture: float, reading_ts: float) -> Optional[str]:
        state = self.state(device_id)
        held = None if state.changed_at is None else reading_ts - state.changed_at
        action = None
        if not state.is_open and soil_moisture < self.config.open_below:
            if held is None or held >= self.config.min_closed_s:
                action = "open"
        elif state.is_open and soil_moisture > self.config.close_above:
            if held is None or held >= self.config.min_open_s:
                action = "close"
        if action is not None:
            state.is_open = action == "open"
            state.changed_at = reading_ts
        return action

    def restore(self, device_id: str, is_open: bool, changed_at: Optional[float]) -> None:
        state = self.state(device_id)
        state.is_open = is_open
        state.changed_at = changed_at
