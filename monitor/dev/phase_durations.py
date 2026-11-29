#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.runstate import PHASE_STALE_S


def durations(data_root: Path) -> dict[str, list[float]]:
    found: dict[str, list[float]] = {}
    for meta_path in sorted(data_root.glob("*/*/meta.json")):
        try:
            phases = json.loads(meta_path.read_text(encoding="utf-8")).get("phases") or {}
        except (OSError, ValueError):
            continue
        moments = sorted((float(ts), name) for name, ts in phases.items() if isinstance(ts, (int, float)))
        for (start, name), (end, _) in zip(moments, moments[1:]):
            found.setdefault(name, []).append(end - start)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Duration of each orchestrator phase from run meta.json files")
    parser.add_argument("data_root", help="experiments/data, the folder that holds <matrix>/<run>/meta.json")
    args = parser.parse_args(argv)
    found = durations(Path(args.data_root))
    print(f"{'phase':14} {'runs':>5} {'median s':>9} {'max s':>8} {'limit s':>8}")
    for name in sorted(found):
        values = found[name]
        limit = PHASE_STALE_S.get(name)
        mark = "  over the limit" if limit is not None and max(values) > limit else ""
        print(f"{name:14} {len(values):5d} {statistics.median(values):9.1f} {max(values):8.1f} {limit if limit is not None else '-':>8}{mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
