from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass
from typing import Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    payload BLOB NOT NULL,
    qos INTEGER NOT NULL,
    msg_id TEXT NOT NULL,
    created_ts REAL NOT NULL
);
"""


@dataclass(frozen=True)
class Record:
    id: int
    topic: str
    payload: bytes
    qos: int
    msg_id: str
    created_ts: float


class DurableQueue:
    def __init__(self, path: str, max_messages: int = 100_000, sync: str = "normal"):
        self.path = path
        self.max_messages = max_messages
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(f"PRAGMA synchronous={'FULL' if sync == 'full' else 'NORMAL'}")
        self._conn.executescript(SCHEMA)
        self._lock = threading.Lock()
        self._count = self._conn.execute("SELECT COUNT(*) FROM queue").fetchone()[0]

    def put(self, topic: str, payload: bytes, qos: int, msg_id: str, created_ts: float) -> int:
        with self._lock:
            dropped = 0
            if self._count >= self.max_messages:
                excess = self._count - self.max_messages + 1
                cursor = self._conn.execute(
                    "DELETE FROM queue WHERE id IN (SELECT id FROM queue ORDER BY id LIMIT ?)", (excess,)
                )
                dropped = cursor.rowcount
                self._count -= dropped
            self._conn.execute(
                "INSERT INTO queue (topic, payload, qos, msg_id, created_ts) VALUES (?, ?, ?, ?, ?)",
                (topic, payload, qos, msg_id, created_ts),
            )
            self._count += 1
            return dropped

    def delete(self, row_id: int) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM queue WHERE id = ?", (row_id,))
            self._count -= cursor.rowcount
            return bool(cursor.rowcount)

    def compact(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def peek(self, limit: int, exclude: Iterable[int] = ()) -> list[Record]:
        excluded = list(exclude)
        sql = "SELECT id, topic, payload, qos, msg_id, created_ts FROM queue"
        if excluded:
            sql += f" WHERE id NOT IN ({','.join('?' * len(excluded))})"
        sql += " ORDER BY id LIMIT ?"
        with self._lock:
            rows = self._conn.execute(sql, (*excluded, limit)).fetchall()
        return [Record(r[0], r[1], bytes(r[2]), r[3], r[4], r[5]) for r in rows]

    def oldest_ts(self) -> float | None:
        with self._lock:
            row = self._conn.execute("SELECT created_ts FROM queue ORDER BY id LIMIT 1").fetchone()
        return row[0] if row else None

    def __len__(self) -> int:
        return self._count

    def close(self) -> None:
        with self._lock:
            self._conn.close()
