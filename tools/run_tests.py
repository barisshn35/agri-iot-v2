#!/usr/bin/env python3
import argparse
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_LIST = ROOT / "tools" / "packages.txt"


def listed_packages():
    return [line.strip() for line in PACKAGE_LIST.read_text().splitlines() if line.strip()]


def venv_python(package_dir):
    if os.name == "nt":
        return package_dir / ".venv" / "Scripts" / "python.exe"
    return package_dir / ".venv" / "bin" / "python"


def ensure_venv(package_dir):
    python = venv_python(package_dir)
    stamp = package_dir / ".venv" / "requirements.stamp"
    requirements = package_dir / "requirements-dev.txt"
    wanted = requirements.read_text()
    if not python.exists():
        venv.create(package_dir / ".venv", with_pip=True, clear=True)
    if not stamp.exists() or stamp.read_text() != wanted:
        subprocess.run(
            [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", "requirements-dev.txt"],
            cwd=package_dir,
            check=True,
        )
        stamp.write_text(wanted)
    return python


def run_package(package):
    package_dir = ROOT / package
    if not (package_dir / "tests").is_dir():
        print(f"[{package}] not present yet, skipped")
        return None
    python = ensure_venv(package_dir)
    print(f"[{package}] running tests", flush=True)
    return subprocess.run([str(python), "-m", "pytest", "-q"], cwd=package_dir).returncode


def matches(package, selector):
    return package == selector or package.endswith("/" + selector)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("packages", nargs="*")
    args = parser.parse_args(argv)
    packages = listed_packages()
    if args.packages:
        packages = [p for p in packages if any(matches(p, s) for s in args.packages)]
        if not packages:
            parser.error("no matching package")
    failed = []
    for package in packages:
        if run_package(package) not in (0, None):
            failed.append(package)
    comments = subprocess.run([sys.executable, str(ROOT / "tools" / "check_no_comments.py")]).returncode
    if comments:
        failed.append("check_no_comments")
    print("failed: " + ", ".join(failed) if failed else "all passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
