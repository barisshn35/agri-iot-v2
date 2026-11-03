from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Hashable


class DedupCache:
    def __init__(self, maxlen: int = 100_000):
        if maxlen < 1:
            raise ValueError("maxlen must be >= 1")
        self.maxlen = maxlen
        self.duplicates = 0
        self._keys: OrderedDict[Hashable, None] = OrderedDict()
        self._lock = threading.Lock()

    def seen(self, key: Hashable) -> bool:
        with self._lock:
            if key in self._keys:
                self._keys.move_to_end(key)
                self.duplicates += 1
                return True
            self._keys[key] = None
            if len(self._keys) > self.maxlen:
                self._keys.popitem(last=False)
            return False

    def forget(self, key: Hashable) -> None:
        with self._lock:
            self._keys.pop(key, None)

    def __len__(self) -> int:
        return len(self._keys)
