import subprocess
import sys
import textwrap
from pathlib import Path

from sfqueue.store import DurableQueue

ROOTS = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2] / "common")]


def fill(queue, count, start=0):
    return [queue.put("t", f"m{i}".encode(), 1, f"id{i}", float(i)) for i in range(start, start + count)]


def ids(queue):
    return [r.msg_id for r in queue.peek(10_000)]


def test_uses_wal_journal(tmp_path):
    queue = DurableQueue(str(tmp_path / "q.db"))
    assert queue._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    queue.close()


def test_fifo_and_persistence_after_reopen(tmp_path):
    path = str(tmp_path / "q.db")
    queue = DurableQueue(path)
    fill(queue, 5)
    queue.delete(queue.peek(1)[0].id)
    queue.close()
    queue = DurableQueue(path)
    assert len(queue) == 4
    assert ids(queue) == ["id1", "id2", "id3", "id4"]
    assert queue.oldest_ts() == 1.0
    queue.close()


def test_drop_oldest_when_full(tmp_path):
    queue = DurableQueue(str(tmp_path / "q.db"), max_messages=3)
    dropped = fill(queue, 5)
    assert len(queue) == 3
    assert ids(queue) == ["id2", "id3", "id4"]
    assert sum(dropped) == 2
    queue.close()


def test_peek_exclude(tmp_path):
    queue = DurableQueue(str(tmp_path / "q.db"))
    fill(queue, 3)
    first = queue.peek(1)[0].id
    assert [r.msg_id for r in queue.peek(1, exclude=[first])] == ["id1"]
    assert queue.delete(first) is True and queue.delete(first) is False
    assert len(queue) == 2
    queue.close()


def test_hard_kill_loses_nothing(tmp_path):
    path = tmp_path / "crash.db"
    script = textwrap.dedent(
        f"""
        import os, sys
        sys.path[:0] = {ROOTS!r}
        from sfqueue.store import DurableQueue
        queue = DurableQueue({str(path)!r})
        for i in range(500):
            queue.put("agri/sensors/e1", b"x", 1, "id%d" % i, float(i))
        os._exit(9)
        """
    )
    process = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60)
    assert process.returncode == 9, process.stderr
    queue = DurableQueue(str(path))
    assert len(queue) == 500
    assert ids(queue)[:3] == ["id0", "id1", "id2"] and ids(queue)[-1] == "id499"
    queue.close()
