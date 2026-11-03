from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEFECTS = ["--invalid", "2", "--incomplete", "1", "--missing-containers", "1", "--failed", "1", "--interrupted", "1", "--partial-labels", "1",
           "--dropped-scoring", "2", "--zero-episode-runs", "2", "--field-excluded", "1"]


def run_module(module: str, *args: str, hash_seed: str = "1") -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONHASHSEED": hash_seed}
    return subprocess.run([sys.executable, "-m", module, *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=900)


def build(base: Path, hash_seed: str) -> tuple[Path, Path]:
    data, out = base / "data_in", base / "output"
    generated = run_module("analysis.make_fake_data", str(data), *DEFECTS, hash_seed=hash_seed)
    assert generated.returncode == 0, generated.stderr
    analysed = run_module("analysis.run", str(data), "--out", str(out), hash_seed=hash_seed)
    assert analysed.returncode == 0, analysed.stderr
    return data, out


@pytest.fixture(scope="session")
def first_build(tmp_path_factory) -> tuple[Path, Path]:
    return build(tmp_path_factory.mktemp("first_campaign"), "1")


@pytest.fixture(scope="session")
def second_build(tmp_path_factory) -> tuple[Path, Path]:
    return build(tmp_path_factory.mktemp("second_place_with_another_name"), "2")


@pytest.fixture(scope="session")
def data_dir(first_build) -> Path:
    return first_build[0]


@pytest.fixture(scope="session")
def out_dir(first_build) -> Path:
    return first_build[1]


@pytest.fixture(scope="session")
def manifest(out_dir) -> dict:
    return json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def comparison():
    path = ROOT / "monitor" / "app" / "comparison.py"
    spec = importlib.util.spec_from_file_location("monitor_comparison", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module
