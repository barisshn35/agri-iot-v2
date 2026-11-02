from __future__ import annotations

import math
import time


def to_ts(seconds: float) -> float:
    return math.floor(seconds * 1000.0) / 1000.0


def now_ts() -> float:
    return to_ts(time.time())
