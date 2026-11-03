#!/usr/bin/env python3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for path in (HERE, HERE.parent / "infra", HERE.parent / "services" / "common"):
    sys.path.insert(0, str(path))

from agri_exp.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
