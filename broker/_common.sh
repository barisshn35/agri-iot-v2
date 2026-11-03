#!/usr/bin/env bash
set -euo pipefail
umask 077
export MSYS2_ARG_CONV_EXCL="/O=;/mosquitto/"
BROKER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export BROKER_DIR

find_python() {
  local candidate
  for candidate in "${PYTHON:-}" python3 python; do
    [ -n "$candidate" ] || continue
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  echo "error: python 3.9 or newer not found, set PYTHON" >&2
  return 1
}

read_secret() {
  local first second
  if [ -t 0 ]; then
    read -r -s -p "$1: " first
    echo >&2
    read -r -s -p "$1 (again): " second
    echo >&2
    [ "$first" = "$second" ] || { echo "error: entries do not match" >&2; return 1; }
  else
    IFS= read -r first || true
  fi
  [ -n "$first" ] || { echo "error: empty secret" >&2; return 1; }
  printf '%s' "$first"
}
