from pathlib import Path

import pytest

FIRMWARE = Path(__file__).resolve().parent.parent
REPO = FIRMWARE.parent


@pytest.fixture
def firmware():
    return FIRMWARE


@pytest.fixture
def repo():
    return REPO


@pytest.fixture
def main_source():
    return (FIRMWARE / "src" / "main.cpp").read_text(encoding="utf-8")
