#!/usr/bin/env bash
set -euo pipefail
INFRA="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

BEGIN_MARK="# BEGIN agri docker-user"
END_MARK="# END agri docker-user"
AFTER_RULES="${UFW_AFTER_RULES:-/etc/ufw/after.rules}"

usage() { echo "usage: firewall-role.sh <access|monitoring|cloud|fog|router|edge> [--also-ssh-from IP] [--inventory FILE] [--dry-run]" >&2; }

ROLE=""
DRY_RUN=0
INVENTORY_ARGS=()
ALSO_SSH=()
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --inventory) INVENTORY_ARGS=(--inventory "${2:?--inventory needs a value}"); shift 2 ;;
    --also-ssh-from)
      [[ "${2:-}" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "error: --also-ssh-from needs an IPv4 address" >&2; exit 2; }
      ALSO_SSH+=("$2")
      shift 2
      ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) [ -z "$ROLE" ] || { usage; exit 2; }; ROLE="$1"; shift ;;
  esac
done
case "$ROLE" in
  access|monitoring|cloud|fog|router|edge) ;;
  *) echo "error: unknown role '$ROLE'" >&2; usage; exit 2 ;;
esac

VALUES="$(PYTHONPATH="$INFRA" "${PYTHON:-python3}" -m agri_infra.inventory export "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}" | tr -d '\r')"
eval "$VALUES"

ufw_do() {
  printf '  ufw'
  printf ' %s' "$@"
  printf '\n'
  if [ "$DRY_RUN" -eq 0 ]; then
    ufw "$@" >/dev/null
  fi
}

allow() {
  ufw_do allow from "$1" to any port "$2" proto "$3" comment "$4"
}

base_rules() {
  if [ "$ROLE" = "$ACCESS_ROLE" ]; then
    allow "$VPN_CIDR" 22 tcp "ssh from vpn clients"
    ufw_do allow "$WIREGUARD_PORT/udp" comment wireguard
  else
    allow "$ACCESS_IP" 22 tcp "ssh from access vm"
  fi
  if [ "$ROLE" != "monitoring" ] && [ "$MONITORING_IP" != "$ACCESS_IP" ]; then
    allow "$MONITORING_IP" 22 tcp "ssh from orchestrator on monitoring"
  fi
  local address
  for address in "${ALSO_SSH[@]+"${ALSO_SSH[@]}"}"; do
    allow "$address" 22 tcp "ssh extra source"
  done
  allow "$MONITORING_IP" "$NODE_EXPORTER_PORT" tcp "node_exporter from monitoring"
  ufw_do delete allow from "$MGMT_CIDR" to any port 22 proto tcp || true
}

docker_block() {
  local port
  printf '%s\n' "$BEGIN_MARK" "*filter" ":DOCKER-USER - [0:0]"
  for port in "$@"; do
    printf '%s\n' "-A DOCKER-USER -p tcp -m conntrack --ctorigdstport $port --ctdir ORIGINAL ! --ctorigsrc $MONITORING_IP/32 -j DROP"
  done
  printf '%s\n' "-A DOCKER-USER -j RETURN" "COMMIT" "$END_MARK"
}

docker_rules() {
  local block current work
  block="$(docker_block "$@")"
  echo "  DOCKER-USER in $AFTER_RULES: published ports $* only from $MONITORING_IP"
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '%s\n' "$block" | sed 's/^/    /'
    return 0
  fi
  [ -f "$AFTER_RULES" ] || { echo "error: $AFTER_RULES not found, is ufw installed?" >&2; exit 1; }
  current="$(sed -n "/^$BEGIN_MARK\$/,/^$END_MARK\$/p" "$AFTER_RULES")"
  if [ "$current" = "$block" ]; then
    echo "  unchanged"
    return 0
  fi
  work="$(mktemp)"
  sed "/^$BEGIN_MARK\$/,/^$END_MARK\$/d" "$AFTER_RULES" > "$work"
  printf '%s\n' "$block" >> "$work"
  cat "$work" > "$AFTER_RULES"
  rm -f "$work"
  if ufw status 2>/dev/null | grep -q "^Status: active"; then
    ufw reload >/dev/null
  fi
}

echo "ufw rules for role $ROLE"
base_rules
case "$ROLE" in
  access)
    ;;
  monitoring)
    allow "$MONITOR_DOCKER_CIDR" "$NODE_EXPORTER_PORT" tcp "node_exporter for the local prometheus container"
    allow "$MGMT_CIDR" 123 udp "chrony server"
    ufw_do allow 443/tcp comment "panel through nsx dnat"
    ufw_do allow 80/tcp comment "panel redirect"
    ;;
  cloud)
    ufw_do allow 8883/tcp comment "mosquitto tls"
    allow "$WAN_A_CIDR" 5201 tcp "iperf3 from fog"
    allow "$WAN_A_CIDR" 5201 udp "iperf3 from fog"
    allow "$MONITORING_IP" "$CADVISOR_PORT" tcp "cadvisor from monitoring"
    docker_rules $PUBLISHED_PORTS_CLOUD
    ;;
  fog)
    allow "$FIELD_CIDR" 1883 tcp "mosquitto field-net"
    allow "$MONITORING_IP" "$FOG_MONITOR_PORT" tcp "mosquitto monitor listener"
    allow "$FIELD_CIDR" 5201 tcp "iperf3 from edge"
    allow "$MONITORING_IP" "$CADVISOR_PORT" tcp "cadvisor from monitoring"
    docker_rules $PUBLISHED_PORTS_FOG
    ;;
  router)
    ufw_do route allow from "$WAN_A_CIDR" to "$WAN_B_CIDR"
    ufw_do route allow from "$WAN_B_CIDR" to "$WAN_A_CIDR"
    ;;
  edge)
    allow "$MONITORING_IP" "$CADVISOR_PORT" tcp "cadvisor from monitoring"
    docker_rules $PUBLISHED_PORTS_EDGE
    ;;
esac
if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run: nothing changed"
fi
exit 0
