#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

usage() {
  cat >&2 <<'USAGE'
usage: check-firewall.sh hub --field-if IF [--inventory FILE]
       check-firewall.sh probe --expect lan|outside [--field-ip IP] [--vpn-ip IP]
hub:   on the hub as root: the rules in place, IPv6 and redirects on the field interface
probe: from another machine: lan = a laptop on the MikroTik LAN, outside = Monitoring through the tunnel
USAGE
}

MODE="${1:-}"
[ $# -gt 0 ] && shift
FIELD_IF=""
EXPECT=""
FIELD_IP=192.168.50.1
VPN_IP=10.30.0.2
INVENTORY_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --field-if) FIELD_IF="${2:?--field-if needs a value}"; shift 2 ;;
    --expect) EXPECT="${2:?--expect needs a value}"; shift 2 ;;
    --field-ip) FIELD_IP="${2:?--field-ip needs a value}"; shift 2 ;;
    --vpn-ip) VPN_IP="${2:?--vpn-ip needs a value}"; shift 2 ;;
    --inventory) INVENTORY_ARGS=(--inventory "${2:?--inventory needs a value}"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done

FAILED=0
pass() { printf 'ok      %s\n' "$*"; }
fail() { printf 'FAILED  %s\n' "$*"; FAILED=1; }

tcp_open() {
  timeout -k 1 3 bash -c 'exec 3<>"/dev/tcp/$1/$2"' tcp-check "$1" "$2" 2>/dev/null
}

probe() {
  local wanted="$1" address="$2" port="$3" what="$4" got
  if tcp_open "$address" "$port"; then got=open; else got=closed; fi
  if [ "$got" = "$wanted" ]; then pass "$got $what"; else fail "$got $what, wanted $wanted"; fi
}

case "$MODE" in
  probe)
    [[ "$FIELD_IP" =~ $RE_IPV4 ]] && [[ "$VPN_IP" =~ $RE_IPV4 ]] || { echo "error: bad address" >&2; exit 2; }
    case "$EXPECT" in
      lan)
        probe open "$FIELD_IP" 1883 "$FIELD_IP:1883 broker from the LAN"
        probe open "$FIELD_IP" 8883 "$FIELD_IP:8883 broker tls from the LAN"
        probe closed "$VPN_IP" 1883 "$VPN_IP:1883 monitor listener from the LAN"
        ;;
      outside)
        probe closed "$FIELD_IP" 1883 "$FIELD_IP:1883 broker from outside the LAN"
        probe closed "$FIELD_IP" 8883 "$FIELD_IP:8883 broker tls from outside the LAN"
        probe open "$VPN_IP" 1883 "$VPN_IP:1883 monitor listener through the tunnel"
        ;;
      *) usage; exit 2 ;;
    esac
    ;;
  hub)
    [[ "$FIELD_IF" =~ $RE_IFACE ]] || { echo "error: --field-if is required" >&2; usage; exit 2; }
    [ "$(id -u)" -eq 0 ] || { echo "error: run as root" >&2; exit 1; }
    EXPECTED="$(bash "$REPO_DIR/infra/firewall-role.sh" hub --field-ap mikrotik --field-if "$FIELD_IF" --cloud-address 203.0.113.10 --dry-run "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}" \
      | sed -n 's/^ *\(-A DOCKER-USER .*\)$/\1/p' | grep -v -- '--ctorigdst' || true)"
    CURRENT="$(iptables -S DOCKER-USER 2>/dev/null || true)"
    while IFS= read -r rule; do
      [ -n "$rule" ] || continue
      if printf '%s\n' "$CURRENT" | grep -qxF -- "$rule"; then pass "DOCKER-USER: $rule"; else fail "DOCKER-USER missing: $rule"; fi
    done <<< "$EXPECTED"
    if printf '%s\n' "$CURRENT" | grep -q -- "-A FORWARD -j DOCKER-USER\|^-N DOCKER-USER"; then pass "DOCKER-USER chain present"; else fail "no DOCKER-USER chain, is Docker running?"; fi
    if iptables -S FORWARD 2>/dev/null | grep -q -- "-j DOCKER-USER"; then pass "FORWARD jumps to DOCKER-USER"; else fail "FORWARD does not jump to DOCKER-USER"; fi
    STATUS="$(ufw status verbose 2>/dev/null || true)"
    if printf '%s\n' "$STATUS" | grep -q "^Status: active"; then pass "ufw active"; else fail "ufw is not active"; fi
    if printf '%s\n' "$STATUS" | grep -q "deny (incoming).*deny (routed)\|Default: deny (incoming), allow (outgoing), deny (routed)"; then pass "ufw defaults: deny incoming, deny routed"; else fail "ufw defaults are not deny incoming and deny routed"; fi
    if printf '%s\n' "$STATUS" | grep -q "8883/tcp on $FIELD_IF.*ALLOW FWD\|8883/tcp.*on $FIELD_IF.*ALLOW FWD\|ALLOW FWD.*br-agri-hub"; then pass "route rule for the gateway container"; else fail "no ufw route rule for br-agri-hub to the Cloud broker"; fi
    [ "$(cat "/proc/sys/net/ipv6/conf/$FIELD_IF/disable_ipv6" 2>/dev/null)" = 1 ] && pass "IPv6 off on $FIELD_IF" || fail "IPv6 is on on $FIELD_IF"
    [ "$(cat "/proc/sys/net/ipv4/conf/$FIELD_IF/send_redirects" 2>/dev/null)" = 0 ] && pass "send_redirects 0 on $FIELD_IF" || fail "send_redirects is not 0 on $FIELD_IF"
    if ip -4 -o addr show dev "$FIELD_IF" 2>/dev/null | grep -q " inet $FIELD_IP/"; then pass "$FIELD_IF has $FIELD_IP"; else fail "$FIELD_IF does not have $FIELD_IP"; fi
    echo "next: on a laptop in the MikroTik LAN run 'bash field/check-firewall.sh probe --expect lan', on Monitoring 'bash field/check-firewall.sh probe --expect outside'"
    ;;
  *) usage; exit 2 ;;
esac
if [ "$FAILED" -ne 0 ]; then
  echo "check-firewall: FAILED"
  exit 1
fi
echo "check-firewall: all passed"
