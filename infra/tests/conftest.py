import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1]
COMPOSE = INFRA / "compose"
REPO = INFRA.parent


def find_bash():
    if os.name != "nt":
        return shutil.which("bash")
    candidates = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe", shutil.which("bash")]
    for candidate in candidates:
        if candidate and os.path.exists(candidate) and "system32" not in str(candidate).lower():
            return str(candidate)
    return None


BASH = find_bash()
needs_bash = pytest.mark.skipif(not BASH, reason="bash not available")


def posix(path):
    return str(path).replace("\\", "/")


def run_script(script, *args, env=None, stdin=None, cwd=None):
    merged = {**os.environ, "PYTHON": sys.executable, **(env or {})}
    merged.pop("PYTHONPATH", None) if "PYTHONPATH" not in (env or {}) else None
    return subprocess.run([BASH, posix(script), *args], input=stdin, capture_output=True, text=True, env=merged, cwd=cwd, timeout=120)


def fake_tool(directory, name, log_name="calls.log", body=""):
    path = Path(directory) / name
    path.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{posix(Path(directory) / log_name)}"\n{body}\nexit 0\n', encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def path_env(directory):
    return {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}


def read_env_file(path):
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            key, _, value = line.partition("=")
            values[key] = value
    return values


TOKEN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?])((?:[^{}]|\$\{[^{}]*\})*))?\}")


def interpolate(text, env):
    def replace(match):
        name, operator, argument = match.group(1), match.group(2), match.group(3) or ""
        value = env.get(name)
        missing = value is None or (value == "" and operator in (":-", ":?"))
        if operator in (":-", "-") and missing:
            return interpolate(argument, env)
        if operator in (":?", "?") and missing:
            raise ValueError(f"{name} required: {argument}")
        return value if value is not None else ""
    previous = None
    while previous != text:
        previous = text
        text = TOKEN.sub(replace, text)
    return text


@pytest.fixture
def real_inventory():
    return str(INFRA / "inventory.yml")


@pytest.fixture
def compose_copy(tmp_path):
    root = tmp_path / "compose"
    root.mkdir()
    for name in ("compose.sh", "switch-placement.sh", "stop-services.sh", "placement.tsv", "placement-sync.tsv"):
        shutil.copy(COMPOSE / name, root / name)
    for vm in ("edge", "fog", "cloud", "hub"):
        (root / vm).mkdir()
        shutil.copy(COMPOSE / vm / "docker-compose.yml", root / vm / "docker-compose.yml")
    return root
