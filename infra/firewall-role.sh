#!/usr/bin/env bash
set -euo pipefail
INFRA="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

BEGIN_MARK="# BEGIN agri docker-user"
END_MARK="# END agri docker-user"
AFTER_RULES="${UFW_AFTER_RULES:-/etc/ufw/after.rules}"

usage() { echo "usage: firewall-role.sh <access|monitoring|cloud|fog|router|edge|hub> [--also-ssh-from IP] [--wifi-if IF] [--uplink-if IF] [--field-ap hostapd|mikrotik|external] [--field-if IF] [--cloud-address IP] [--cloud-if IF] [--inventory FILE] [--dry-run]" >&2; }

ROLE=""
DRY_RUN=0
INVENTORY_ARGS=()
ALSO_SSH=()
WIFI_IF=""
UPLINK_IF=""
FIELD_AP=hostapd
FIELD_IF=""
CLOUD_ADDRESS=""
CLOUD_IF=""
HUB_BRIDGE=br-agri-hub
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --inventory) INVENTORY_ARGS=(--inventory "${2:?--inventory needs a value}"); shift 2 ;;
    --wifi-if) WIFI_IF="${2:?--wifi-if needs a value}"; shift 2 ;;
    --uplink-if) UPLINK_IF="${2:?--uplink-if needs a value}"; shift 2 ;;
    --field-ap) FIELD_AP="${2:?--field-ap needs a value}"; shift 2 ;;
    --field-if) FIELD_IF="${2:?--field-if needs a value}"; shift 2 ;;
    --cloud-address) CLOUD_ADDRESS="${2:?--cloud-address needs a value}"; shift 2 ;;
    --cloud-if) CLOUD_IF="${2:?--cloud-if needs a value}"; shift 2 ;;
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
  access|monitoring|cloud|fog|router|edge|hub) ;;
  *) echo "error: unknown role '$ROLE'" >&2; usage; exit 2 ;;
esac

VALUES="$(PYTHONPATH="$INFRA" "${PYTHON:-python3}" -m agri_infra.inventory export "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}" | tr -d '\r')"
eval "$VALUES"

case "$FIELD_AP" in
  hostapd|mikrotik|external) ;;
  *) echo "error: --field-ap must be hostapd, mikrotik or external" >&2; exit 2 ;;
esac
RE_NAME='^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$'
RE_ADDRESS='^[0-9]{1,3}(\.[0-9]{1,3}){3}$'
if [ "$ROLE" = hub ] && [ "$FIELD_AP" != hostapd ]; then
  [ -n "$HUB_VPN_IP" ] || { echo "error: field_hub.vpn_ip is empty in the inventory" >&2; exit 2; }
  if [ "$DRY_RUN" -eq 1 ]; then
    FIELD_IF="${FIELD_IF:-<field interface>}"
    CLOUD_ADDRESS="${CLOUD_ADDRESS:-<cloud address>}"
  else
    [[ "$FIELD_IF" =~ $RE_NAME ]] || { echo "error: role hub with --field-ap $FIELD_AP needs --field-if" >&2; exit 2; }
    [[ "$CLOUD_ADDRESS" =~ $RE_ADDRESS ]] || { echo "error: role hub with --field-ap $FIELD_AP needs --cloud-address" >&2; exit 2; }
  fi
  CLOUD_IF="${CLOUD_IF:-$FIELD_IF}"
elif [ "$ROLE" = hub ]; then
  [ -n "$HUB_VPN_IP" ] || { echo "error: field_hub.vpn_ip is empty in the inventory" >&2; exit 2; }
  if [ "$DRY_RUN" -eq 1 ]; then
    WIFI_IF="${WIFI_IF:-<wifi interface>}"
    UPLINK_IF="${UPLINK_IF:-<uplink interface>}"
  fi
  [ -n "$WIFI_IF" ] && [ -n "$UPLINK_IF" ] || { echo "error: role hub needs --wifi-if and --uplink-if" >&2; exit 2; }
fi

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

hub_rules() {
  allow "$HUB_FIELD_CIDR" 1883 tcp "mosquitto from the field network"
  allow "$HUB_FIELD_CIDR" 8883 tcp "mosquitto tls from the field network"
  allow "$HUB_FIELD_CIDR" 123 udp "chrony from the field network"
  ufw_do allow in on "$WIFI_IF" to any port 67 proto udp comment "dhcp for the nodes"
  ufw_do allow in on "$UPLINK_IF" to any port 22 proto tcp comment "ssh from the uplink"
  ufw_do delete allow from "$HUB_FIELD_CIDR" to any port 22 proto tcp || true
  local port
  for port in 22 "$NODE_EXPORTER_PORT" $HUB_PUBLISHED_PORTS; do
    ufw_do allow in on "$HUB_WG_IF" from "$HUB_MONITOR_SOURCE" to any port "$port" proto tcp comment "monitoring through the tunnel"
  done
  ufw_do default deny routed
  ufw_do route deny in on "$WIFI_IF" out on "$UPLINK_IF" comment "no internet from the field network"
}

hub_lan_rules() {
  ufw_do default deny incoming
  ufw_do default allow outgoing
  ufw_do default deny routed
  ufw_do allow in on "$FIELD_IF" from "$HUB_FIELD_CIDR" to any port 1883 proto tcp comment "mosquitto from the field network"
  ufw_do allow in on "$FIELD_IF" from "$HUB_FIELD_CIDR" to any port 8883 proto tcp comment "mosquitto tls from the field network"
  ufw_do allow in on "$FIELD_IF" from "$HUB_FIELD_CIDR" to any port 123 proto udp comment "chrony for the field network"
  ufw_do allow in on "$FIELD_IF" from "$HUB_FIELD_CIDR" to any port 22 proto tcp comment "ssh from the field network"
  local port
  for port in 22 "$NODE_EXPORTER_PORT" $HUB_PUBLISHED_PORTS; do
    ufw_do allow in on "$HUB_WG_IF" from "$HUB_MONITOR_SOURCE" to any port "$port" proto tcp comment "monitoring through the tunnel"
  done
  ufw_do route allow in on "$HUB_BRIDGE" out on "$CLOUD_IF" to "$CLOUD_ADDRESS" port 8883 proto tcp comment "hub gateway to the cloud broker"
}

hub_lan_docker_block() {
  printf '%s\n' "$BEGIN_MARK" "*filter" ":DOCKER-USER - [0:0]"
  printf '%s\n' "-A DOCKER-USER -p tcp -m multiport --dports 1883,8883 -m conntrack --ctstate DNAT ! -i $FIELD_IF -j DROP"
  printf '%s\n' "-A DOCKER-USER -p tcp -m multiport --dports 1883,8883 -m conntrack --ctstate DNAT ! -s $HUB_FIELD_CIDR -j DROP"
  printf '%s\n' "-A DOCKER-USER -p tcp --dport 1884 -m conntrack --ctstate DNAT ! -i $HUB_WG_IF -j DROP"
  local port
  for port in $HUB_PUBLISHED_PORTS; do
    printf '%s\n' "-A DOCKER-USER ! -i $HUB_WG_IF -p tcp -m conntrack --ctorigdst $HUB_VPN_IP --ctorigdstport $port --ctdir ORIGINAL -j DROP"
    printf '%s\n' "-A DOCKER-USER -p tcp -m conntrack --ctorigdst $HUB_VPN_IP --ctorigdstport $port --ctdir ORIGINAL ! --ctorigsrc $HUB_MONITOR_SOURCE/32 -j DROP"
  done
  printf '%s\n' "-A DOCKER-USER -i $FIELD_IF -p tcp -m conntrack --ctstate DNAT -m multiport ! --dports 1883,8883 -j DROP"
  printf '%s\n' "-A DOCKER-USER -j RETURN" "COMMIT" "$END_MARK"
}

hub_docker_block() {
  printf '%s\n' "$BEGIN_MARK" "*filter" ":DOCKER-USER - [0:0]"
  local port
  for port in 1883 8883; do
    printf '%s\n' "-A DOCKER-USER -p tcp -m conntrack --ctorigdst $HUB_FIELD_IP --ctorigdstport $port --ctdir ORIGINAL ! --ctorigsrc $HUB_FIELD_CIDR -j DROP"
  done
  for port in $HUB_PUBLISHED_PORTS; do
    printf '%s\n' "-A DOCKER-USER ! -i $HUB_WG_IF -p tcp -m conntrack --ctorigdst $HUB_VPN_IP --ctorigdstport $port --ctdir ORIGINAL -j DROP"
    printf '%s\n' "-A DOCKER-USER -p tcp -m conntrack --ctorigdst $HUB_VPN_IP --ctorigdstport $port --ctdir ORIGINAL ! --ctorigsrc $HUB_MONITOR_SOURCE/32 -j DROP"
  done
  printf '%s\n' "-A DOCKER-USER -j RETURN" "COMMIT" "$END_MARK"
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
  echo "  DOCKER-USER in $AFTER_RULES: published ports $* only from $MONITORING_IP"
  write_docker_block "$(docker_block "$@")"
}

write_docker_block() {
  local block current work
  block="$1"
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
if [ "$ROLE" = hub ] && [ "$FIELD_AP" != hostapd ]; then
  hub_lan_rules
elif [ "$ROLE" = hub ]; then
  hub_rules
else
  base_rules
fi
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
  hub)
    if [ "$FIELD_AP" != hostapd ]; then
      echo "  DOCKER-USER in $AFTER_RULES: 1883 and 8883 only in on $FIELD_IF from $HUB_FIELD_CIDR, whatever the address; 1884 only in on $HUB_WG_IF; $HUB_PUBLISHED_PORTS on $HUB_VPN_IP only from $HUB_MONITOR_SOURCE on $HUB_WG_IF; nothing else from $FIELD_IF to a container"
      write_docker_block "$(hub_lan_docker_block)"
    else
      echo "  DOCKER-USER in $AFTER_RULES: 1883 and 8883 on $HUB_FIELD_IP only from $HUB_FIELD_CIDR; $HUB_PUBLISHED_PORTS on $HUB_VPN_IP only from $HUB_MONITOR_SOURCE on $HUB_WG_IF"
      write_docker_block "$(hub_docker_block)"
    fi
    ;;
esac
if [ "$DRY_RUN" -eq 1 ]; then
  echo "dry-run: nothing changed"
fi
exit 0
