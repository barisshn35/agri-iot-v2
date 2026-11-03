#!/usr/bin/env bash
set -euo pipefail
INFRA="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() { echo "usage: forward-hub.sh [--mgmt-if IF] [--wg-if IF] [--inventory FILE] [--dry-run]" >&2; }

MGMT_IF=""
WG_IF=wg0
DRY_RUN=0
INVENTORY_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --mgmt-if) MGMT_IF="${2:?--mgmt-if needs a value}"; shift 2 ;;
    --wg-if) WG_IF="${2:?--wg-if needs a value}"; shift 2 ;;
    --inventory) INVENTORY_ARGS=(--inventory "${2:?--inventory needs a value}"); shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done

VALUES="$(PYTHONPATH="$INFRA" "${PYTHON:-python3}" -m agri_infra.inventory export "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}" | tr -d '\r')"
eval "$VALUES"
if [ "$ACCESS_ON_MONITORING" = 1 ]; then
  echo "WireGuard runs on the Monitoring VM, nothing to forward: Monitoring reaches the hub directly with source $HUB_MONITOR_SOURCE"
  exit 0
fi
[ -n "$HUB_VPN_IP" ] || { echo "error: field_hub.vpn_ip is empty in the inventory" >&2; exit 2; }
if [ -z "$MGMT_IF" ]; then
  MGMT_IF="$(ip -o route get "$MGMT_GATEWAY" 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' || true)"
fi
if [ -z "$MGMT_IF" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    MGMT_IF="<mgmt interface>"
  else
    echo "error: cannot find the mgmt interface, give --mgmt-if" >&2
    exit 2
  fi
fi

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '  [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

if [ "$DRY_RUN" -eq 0 ]; then
  [ "$(id -u)" -eq 0 ] || { echo "error: run as root or use --dry-run" >&2; exit 1; }
  if iptables -t nat -S POSTROUTING 2>/dev/null | grep -q -- "-o $WG_IF "; then
    echo "error: a NAT rule leaves through $WG_IF, the hub would not see the Monitoring address" >&2
    exit 1
  fi
fi

echo "forward $MONITORING_IP -> $HUB_VPN_IP through $WG_IF, source address kept"
run ufw default deny routed
PORTS=" "
for port in "$NODE_EXPORTER_PORT" $HUB_PUBLISHED_PORTS; do
  case "$PORTS" in
    *" $port "*) continue ;;
  esac
  PORTS="$PORTS$port "
  run ufw route allow in on "$MGMT_IF" out on "$WG_IF" from "$MONITORING_IP" to "$HUB_VPN_IP" port "$port" proto tcp comment "monitoring to hub"
done
[ "$DRY_RUN" -eq 0 ] || echo "dry-run: nothing changed"
