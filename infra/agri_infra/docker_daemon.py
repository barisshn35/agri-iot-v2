from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from typing import Any

DEFAULT_PATH = "/etc/docker/daemon.json"
LOG_DRIVER = "json-file"
LOG_OPTS = {"max-size": "10m", "max-file": "3"}
FEATURES = {"containerd-snapshotter": False}


class DaemonConfigError(Exception):
    pass


def read(path: str) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return None
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as error:
        raise DaemonConfigError(f"{path} is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise DaemonConfigError(f"{path} must hold a JSON object")
    return data


def merge(current: dict[str, Any] | None) -> dict[str, Any]:
    merged = json.loads(json.dumps(current or {}))
    merged.setdefault("log-driver", LOG_DRIVER)
    if merged["log-driver"] == LOG_DRIVER:
        options = merged.get("log-opts")
        if not isinstance(options, dict):
            if options is not None:
                raise DaemonConfigError("log-opts must be a JSON object")
            options = merged["log-opts"] = {}
        for key, value in LOG_OPTS.items():
            options.setdefault(key, value)
    features = merged.get("features")
    if not isinstance(features, dict):
        if features is not None:
            raise DaemonConfigError("features must be a JSON object")
        features = merged["features"] = {}
    features.update(FEATURES)
    return merged


def render(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n"


def write(path: str, text: str) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".daemon.", suffix=".json", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docker-daemon", description="Merge the agri-iot keys into the Docker daemon.json")
    parser.add_argument("--path", default=DEFAULT_PATH)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        current = read(args.path)
        merged = merge(current)
    except DaemonConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if current == merged:
        print(f"unchanged: {args.path}")
        return 0
    text = render(merged)
    if args.dry_run:
        print(f"writing: {args.path} (dry-run)")
        print(text, end="")
        return 0
    write(args.path, text)
    print(f"writing: {args.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
