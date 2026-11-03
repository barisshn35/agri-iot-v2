import re
from pathlib import Path

import pytest

SERVICES = Path(__file__).resolve().parents[2]
PORTS = {"decision": "9108", "vsensors": "9109", "gateway": "9110"}


def logical_lines(path):
    text = path.read_text(encoding="utf-8").replace("\\\n", " ")
    return [line.strip() for line in text.splitlines() if line.strip()]


@pytest.mark.parametrize("service", PORTS)
def test_runs_as_non_root_without_comments(service):
    path = SERVICES / service / "Dockerfile"
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    assert all(not line.lstrip().startswith("#") or line.startswith("# syntax=") for line in raw_lines)
    lines = logical_lines(path)
    users = [line for line in lines if line.startswith("USER ")]
    assert users and users[-1].split()[1].split(":")[0] not in ("root", "0")
    assert f"EXPOSE {PORTS[service]}" in lines
    assert any(line.startswith("HEALTHCHECK ") for line in lines)
    assert lines[-1] == f'CMD ["python", "-m", "{service}"]'


@pytest.mark.parametrize("service", PORTS)
def test_every_copied_path_exists_in_the_services_context(service):
    for line in logical_lines(SERVICES / service / "Dockerfile"):
        if line.startswith("COPY ") and "--from" not in line:
            sources = [part for part in line.split()[1:-1] if not part.startswith("--")]
            assert sources
            for source in sources:
                assert (SERVICES / source).exists(), source


@pytest.mark.parametrize("service", [*PORTS, "common"])
def test_requirements_are_pinned(service):
    for line in (SERVICES / service / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("-r "):
            assert (SERVICES / service / line.split()[1]).exists()
        elif line.strip():
            assert re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9.]*", line.strip()), line


def test_context_ignore_file_keeps_tests_and_virtual_environments_out():
    ignored = (SERVICES / ".dockerignore").read_text(encoding="utf-8").split()
    assert {"**/.venv", "**/tests", "**/__pycache__", "**/*.db"} <= set(ignored)
