#!/usr/bin/env bash
set -euo pipefail
INFRA="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() { echo "usage: edge-new.sh <k> [--out DIR] [--inventory FILE] [--targets-dir DIR] [--update-inventory] [--env-target FILE] [--apply] [--dry-run]" >&2; }

APPLY=0
DRY_RUN=0
ENV_TARGET=/etc/agri-iot/edge.env
INDEX=""
PY_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --dry-run) DRY_RUN=1; PY_ARGS+=(--dry-run); shift ;;
    --env-target) ENV_TARGET="${2:?--env-target needs a value}"; shift 2 ;;
    --out|--inventory|--targets-dir) PY_ARGS+=("$1" "${2:?$1 needs a value}"); shift 2 ;;
    --update-inventory) PY_ARGS+=("$1"); shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) [ -z "$INDEX" ] || { usage; exit 2; }; INDEX="$1"; shift ;;
  esac
done
[[ "$INDEX" =~ ^[1-9][0-9]*$ ]] || { echo "error: k must be a positive integer" >&2; usage; exit 2; }

OUTPUT="$(PYTHONPATH="$INFRA" "${PYTHON:-python3}" -m agri_infra.edge "$INDEX" "${PY_ARGS[@]+"${PY_ARGS[@]}"}" | tr -d '\r')"
printf '%s\n' "$OUTPUT"

if [ "$APPLY" -eq 0 ]; then
  exit 0
fi
NAME="edge$INDEX"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "would set hostname $NAME, install $ENV_TARGET and the netplan file, and create the vsensors data directory"
  exit 0
fi
[ "$EUID" -eq 0 ] || { echo "error: --apply needs root" >&2; exit 1; }
DIRECTORY="$(printf '%s\n' "$OUTPUT" | sed -n 's/^OUT=//p')"
if [ "$(hostnamectl --static 2>/dev/null || hostname)" != "$NAME" ]; then
  hostnamectl set-hostname "$NAME"
fi
if grep -q '^127\.0\.1\.1' /etc/hosts; then
  sed -i "s/^127\.0\.1\.1.*/127.0.1.1 $NAME/" /etc/hosts
else
  echo "127.0.1.1 $NAME" >> /etc/hosts
fi
install -D -m 0644 "$DIRECTORY/edge.env" "$ENV_TARGET"
install -d -m 0755 -o 10001 -g 10001 /var/lib/agri-iot/vsensors
bash "$INFRA/netplan/install.sh" "$DIRECTORY/netplan/60-agri-iot.yaml"
