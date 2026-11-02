from __future__ import annotations


class TokenBucket:
    def __init__(self, rate: float, capacity: float, now: float):
        self.rate = rate
        self.capacity = max(1.0, capacity)
        self._tokens = self.capacity
        self._last = now

    def available(self, now: float) -> int:
        if now > self._last:
            self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
            self._last = now
        return int(self._tokens + 1e-3)

    def consume(self, count: int = 1) -> None:
        self._tokens -= count
