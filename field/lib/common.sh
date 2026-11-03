#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C

FIELD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
REPO_DIR="$(cd "$FIELD_DIR/.." && pwd -P)"
COMPOSE_DIR="${COMPOSE_DIR:-$REPO_DIR/infra/compose}"
HUB_ENV_FILE="${HUB_ENV_FILE:-$COMPOSE_DIR/hub/.env}"
FIELD_DATA_DIR="${FIELD_DATA_DIR:-/var/lib/agri-iot/field}"
RE_IPV4='^(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])){3}$'
RE_RUN_ID='^[A-Za-z0-9][A-Za-z0-9_:-]{0,39}$'
RE_PORT='^[1-9][0-9]{0,4}$'
RE_IFACE='^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$'

now_epoch() { date +%s.%3N; }

env_value() {
  local file="$1" key="$2"
  [ -r "$file" ] || return 0
  sed -n "s/^$key=//p" "$file" | tail -n 1 | tr -d '\r'
}

require_root() {
  [ "$(id -u)" -eq 0 ] || { echo "error: run as root or use --dry-run" >&2; exit 1; }
}

resolve_cloud_address() {
  local value="$1"
  [ -n "$value" ] || value="$(env_value "$HUB_ENV_FILE" UPSTREAM_MQTT_HOST)"
  if [ -z "$value" ]; then
    echo "error: no Cloud address: set UPSTREAM_MQTT_HOST in $HUB_ENV_FILE or give --cloud-address" >&2
    exit 2
  fi
  if [[ ! "$value" =~ $RE_IPV4 ]]; then
    [[ "$value" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || { echo "error: bad Cloud address '$value'" >&2; exit 2; }
    value="$(getent ahostsv4 "$value" 2>/dev/null | awk 'NR==1 {print $1}' || true)"
    [[ "$value" =~ $RE_IPV4 ]] || { echo "error: cannot resolve the Cloud address" >&2; exit 2; }
  fi
  printf '%s\n' "$value"
}

resolve_cloud_port() {
  local value="$1"
  [ -n "$value" ] || value="$(env_value "$HUB_ENV_FILE" UPSTREAM_MQTT_PORT)"
  value="${value:-8883}"
  [[ "$value" =~ $RE_PORT ]] || { echo "error: bad Cloud port '$value'" >&2; exit 2; }
  printf '%s\n' "$value"
}
