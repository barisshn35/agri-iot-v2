#!/usr/bin/env bash
set -euo pipefail
INFRA="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BEFORE_RULES="${UFW_BEFORE_RULES:-/etc/ufw/before.rules}"
BEGIN_MARK="# BEGIN agri hub-return-only"
END_MARK="# END agri hub-return-only"
REQUIRED_MARK="# End required lines"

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
[ -n "$HUB_VPN_IP" ] || { echo "error: field_hub.vpn_ip is empty in the inventory" >&2; exit 2; }

return_only_block() {
  printf '%s\n' "$BEGIN_MARK"
  local chain ntp_chain=ufw-before-forward
  [ "$ACCESS_ON_MONITORING" = 1 ] && ntp_chain=ufw-before-input
  for chain in ufw-before-input ufw-before-forward; do
    printf '%s\n' "-A $chain -i $WG_IF -s $HUB_VPN_IP/32 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
    [ "$chain" = "$ntp_chain" ] && printf '%s\n' "-A $chain -i $WG_IF -s $HUB_VPN_IP/32 -d $HUB_MONITOR_SOURCE/32 -p udp --dport 123 -j ACCEPT"
    printf '%s\n' "-A $chain -i $WG_IF -s $HUB_VPN_IP/32 -j DROP"
  done
  printf '%s\n' "$END_MARK"
}

write_return_only_block() {
  local block current work
  block="$(return_only_block)"
  echo "hub $HUB_VPN_IP may only answer: no new connection from it into this host or mgmt-net, except UDP 123 to $HUB_MONITOR_SOURCE"
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '%s\n' "$block" | sed 's/^/    /'
    return 0
  fi
  [ -f "$BEFORE_RULES" ] || { echo "error: $BEFORE_RULES not found, is ufw installed?" >&2; exit 1; }
  grep -q "^$REQUIRED_MARK\$" "$BEFORE_RULES" || { echo "error: '$REQUIRED_MARK' not found in $BEFORE_RULES, the rules must come first" >&2; exit 1; }
  current="$(sed -n "/^$BEGIN_MARK\$/,/^$END_MARK\$/p" "$BEFORE_RULES")"
  if [ "$current" = "$block" ]; then
    echo "  unchanged"
    return 0
  fi
  work="$(mktemp)"
  sed "/^$BEGIN_MARK\$/,/^$END_MARK\$/d" "$BEFORE_RULES" > "$work"
  awk -v block="$block" -v mark="$REQUIRED_MARK" '{ print } $0 == mark { print block }' "$work" > "$BEFORE_RULES"
  rm -f "$work"
  RELOAD=1
}

RELOAD=0
if [ "$DRY_RUN" -eq 0 ]; then
  [ "$(id -u)" -eq 0 ] || { echo "error: run as root or use --dry-run" >&2; exit 1; }
fi
if [ "$ACCESS_ON_MONITORING" = 1 ]; then
  write_return_only_block
  [ "$RELOAD" -eq 0 ] || ufw reload
  echo "WireGuard runs on the Monitoring VM, nothing to forward: Monitoring reaches the hub directly with source $HUB_MONITOR_SOURCE"
  exit 0
fi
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
  if iptables -t nat -S POSTROUTING 2>/dev/null | grep -q -- "-o $WG_IF "; then
    echo "error: a NAT rule leaves through $WG_IF, the hub would not see the Monitoring address" >&2
    exit 1
  fi
fi

write_return_only_block
echo "forward $MONITORING_IP -> $HUB_VPN_IP through $WG_IF, source address kept"
run ufw default deny routed
PORTS=" "
for port in 22 "$NODE_EXPORTER_PORT" $HUB_PUBLISHED_PORTS; do
  case "$PORTS" in
    *" $port "*) continue ;;
  esac
  PORTS="$PORTS$port "
  run ufw route allow in on "$MGMT_IF" out on "$WG_IF" from "$MONITORING_IP" to "$HUB_VPN_IP" port "$port" proto tcp comment "monitoring to hub"
done
[ "$RELOAD" -eq 0 ] || ufw reload
[ "$DRY_RUN" -eq 0 ] || echo "dry-run: nothing changed"
