#!/usr/bin/env bash
set -euo pipefail
INFRA="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HERE="$INFRA/access"

usage() { echo "usage: setup-access.sh [--mgmt-if IF] [--inventory FILE] [--wg-dir DIR] [--dry-run]" >&2; }

MGMT_IF=""
DRY_RUN=0
WG_DIR=/etc/wireguard
INVENTORY_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --mgmt-if) MGMT_IF="${2:?--mgmt-if needs a value}"; shift 2 ;;
    --inventory) INVENTORY_ARGS=(--inventory "${2:?--inventory needs a value}"); shift 2 ;;
    --wg-dir) WG_DIR="${2:?--wg-dir needs a value}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done

VALUES="$(PYTHONPATH="$INFRA" "${PYTHON:-python3}" -m agri_infra.inventory export "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}" | tr -d '\r')"
eval "$VALUES"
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
SERVER_ADDRESS="${VPN_CIDR%.*}.1/${VPN_CIDR#*/}"

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '  [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

CONFIG="$(sed -e "s|@SERVER_ADDRESS@|$SERVER_ADDRESS|" -e "s|@PORT@|$WIREGUARD_PORT|" -e "s|@WG_DIR@|$WG_DIR|g" \
  -e "s|@VPN_CIDR@|$VPN_CIDR|g" -e "s|@MGMT_IF@|$MGMT_IF|g" "$HERE/wg0.conf.example")"

echo "WireGuard server: $SERVER_ADDRESS, UDP $WIREGUARD_PORT, NAT $VPN_CIDR out of $MGMT_IF"
if [ "$DRY_RUN" -eq 1 ]; then
  printf '%s\n' "$CONFIG" | sed 's/^/  | /'
else
  [ "$EUID" -eq 0 ] || { echo "error: run as root or use --dry-run" >&2; exit 1; }
fi
if ! command -v wg >/dev/null 2>&1; then
  run apt-get update -q
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q wireguard
fi
run install -d -m 0700 "$WG_DIR"
if [ -f "$WG_DIR/server.key" ]; then
  echo "server key exists, kept"
elif [ "$DRY_RUN" -eq 1 ]; then
  echo "  [dry-run] generate $WG_DIR/server.key and server.pub"
else
  (umask 077 && wg genkey > "$WG_DIR/server.key")
  wg pubkey < "$WG_DIR/server.key" > "$WG_DIR/server.pub"
fi
if [ "$DRY_RUN" -eq 0 ]; then
  if [ -f "$WG_DIR/wg0.conf" ]; then
    echo "keeping $WG_DIR/wg0.conf and its peers"
  else
    (umask 077 && printf '%s\n' "$CONFIG" > "$WG_DIR/wg0.conf")
  fi
  printf '%s\n' "net.ipv4.ip_forward=1" > /etc/sysctl.d/99-agri-access.conf
  sysctl -q -p /etc/sysctl.d/99-agri-access.conf
else
  echo "  [dry-run] net.ipv4.ip_forward=1 in /etc/sysctl.d/99-agri-access.conf"
fi
run ufw allow "$WIREGUARD_PORT/udp" comment wireguard
run ufw route allow in on wg0 out on "$MGMT_IF"
run systemctl enable --now wg-quick@wg0
if [ "$DRY_RUN" -eq 0 ]; then
  echo "server public key: $(cat "$WG_DIR/server.pub")"
else
  echo "dry-run: nothing changed"
fi
