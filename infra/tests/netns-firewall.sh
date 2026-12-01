#!/usr/bin/env bash
set -euo pipefail

usage() { echo "usage: netns-firewall.sh <dry-run output of: firewall-role.sh hub --field-ap mikrotik --field-if hub-field --cloud-address 203.0.113.10 --dry-run>" >&2; }

RULES_FILE="${1:-}"
[ -r "$RULES_FILE" ] || { usage; exit 2; }
[ "$(id -u)" -eq 0 ] || { echo "error: needs root for network namespaces" >&2; exit 2; }

FIELD_IF=hub-field
BRIDGE=br-agri-hub
CLOUD=203.0.113.10
PREFIX="agri$$"
NS_HUB="$PREFIX-hub"
NS_LAN="$PREFIX-lan"
NS_VPN="$PREFIX-vpn"
NS_CTR="$PREFIX-ctr"
NS_CLOUD="$PREFIX-cloud"
PIDS=()
FAILED=0

cleanup() {
  local pid ns
  for pid in "${PIDS[@]+"${PIDS[@]}"}"; do kill "$pid" 2>/dev/null || true; done
  for ns in "$NS_HUB" "$NS_LAN" "$NS_VPN" "$NS_CTR" "$NS_CLOUD"; do ip netns delete "$ns" 2>/dev/null || true; done
}
trap cleanup EXIT

in_ns() { local ns="$1"; shift; ip netns exec "$ns" "$@"; }

link() {
  local left_ns="$1" left="$2" right_ns="$3" right="$4"
  ip link add "tmp$$a" type veth peer name "tmp$$b"
  ip link set "tmp$$a" netns "$left_ns"
  ip link set "tmp$$b" netns "$right_ns"
  in_ns "$left_ns" ip link set "tmp$$a" name "$left"
  in_ns "$right_ns" ip link set "tmp$$b" name "$right"
  in_ns "$left_ns" ip link set "$left" up
  in_ns "$right_ns" ip link set "$right" up
}

for ns in "$NS_HUB" "$NS_LAN" "$NS_VPN" "$NS_CTR" "$NS_CLOUD"; do
  ip netns add "$ns"
  in_ns "$ns" ip link set lo up
  in_ns "$ns" sysctl -qw net.ipv4.conf.all.rp_filter=0 net.ipv4.conf.default.rp_filter=0
done

link "$NS_HUB" "$FIELD_IF" "$NS_LAN" lan0
link "$NS_HUB" wg0 "$NS_VPN" vpn0
link "$NS_HUB" "$BRIDGE" "$NS_CTR" eth0
link "$NS_LAN" lanwan "$NS_CLOUD" cloud0

in_ns "$NS_HUB" ip addr add 192.168.50.1/24 dev "$FIELD_IF"
in_ns "$NS_HUB" ip addr add 10.30.0.2/24 dev wg0
in_ns "$NS_HUB" ip addr add 172.30.4.1/24 dev "$BRIDGE"
in_ns "$NS_HUB" ip route add default via 192.168.50.254
in_ns "$NS_HUB" ip route add 10.20.0.0/24 via 10.30.0.1 dev wg0
in_ns "$NS_HUB" sysctl -qw net.ipv4.ip_forward=1

in_ns "$NS_LAN" ip addr add 192.168.50.10/24 dev lan0
in_ns "$NS_LAN" ip addr add 192.168.50.254/24 dev lan0
in_ns "$NS_LAN" ip addr add 203.0.113.1/24 dev lanwan
in_ns "$NS_LAN" ip route add 10.30.0.0/24 via 192.168.50.1
in_ns "$NS_LAN" sysctl -qw net.ipv4.ip_forward=1

in_ns "$NS_VPN" ip addr add 10.30.0.1/24 dev vpn0
in_ns "$NS_VPN" ip addr add 10.20.0.10/32 dev vpn0
in_ns "$NS_VPN" ip route add 192.168.50.0/24 via 10.30.0.2

in_ns "$NS_CTR" ip addr add 172.30.4.2/24 dev eth0
in_ns "$NS_CTR" ip route add default via 172.30.4.1

in_ns "$NS_CLOUD" ip addr add "$CLOUD/24" dev cloud0
in_ns "$NS_CLOUD" ip route add default via 203.0.113.1

in_ns "$NS_HUB" iptables -t nat -A PREROUTING -d 192.168.50.1 -p tcp --dport 1883 -j DNAT --to-destination 172.30.4.2:1883
in_ns "$NS_HUB" iptables -t nat -A PREROUTING -d 192.168.50.1 -p tcp --dport 8883 -j DNAT --to-destination 172.30.4.2:8883
in_ns "$NS_HUB" iptables -t nat -A PREROUTING -d 10.30.0.2 -p tcp --dport 1883 -j DNAT --to-destination 172.30.4.2:1884
in_ns "$NS_HUB" iptables -t nat -A POSTROUTING -s 172.30.4.0/24 ! -o "$BRIDGE" -j MASQUERADE
in_ns "$NS_HUB" iptables -N DOCKER-USER
in_ns "$NS_HUB" iptables -P FORWARD DROP
in_ns "$NS_HUB" iptables -A FORWARD -j DOCKER-USER
in_ns "$NS_HUB" iptables -A FORWARD -o "$BRIDGE" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
in_ns "$NS_HUB" iptables -A FORWARD -o "$BRIDGE" -m conntrack --ctstate DNAT -j ACCEPT
in_ns "$NS_HUB" iptables -A FORWARD -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT

DOCKER_RULES=0
while read -r -a words; do
  [ "${#words[@]}" -gt 1 ] && [ "${words[0]}" = "-A" ] && [ "${words[1]}" = DOCKER-USER ] || continue
  in_ns "$NS_HUB" iptables "${words[@]}"
  DOCKER_RULES=$((DOCKER_RULES + 1))
done < "$RULES_FILE"
[ "$DOCKER_RULES" -ge 4 ] || { echo "error: no DOCKER-USER rules in $RULES_FILE" >&2; exit 2; }

ROUTES=0
while IFS= read -r line; do
  if [[ "$line" =~ ufw\ route\ allow\ in\ on\ ([^ ]+)\ out\ on\ ([^ ]+)\ to\ ([0-9.]+)\ port\ ([0-9]+)\ proto\ (tcp|udp) ]]; then
    in_ns "$NS_HUB" iptables -A FORWARD -i "${BASH_REMATCH[1]}" -o "${BASH_REMATCH[2]}" -d "${BASH_REMATCH[3]}" -p "${BASH_REMATCH[5]}" --dport "${BASH_REMATCH[4]}" -j ACCEPT
    ROUTES=$((ROUTES + 1))
  fi
done < "$RULES_FILE"
[ "$ROUTES" -eq 1 ] || { echo "error: expected one ufw route rule in $RULES_FILE, found $ROUTES" >&2; exit 2; }

LISTEN='import socket, sys, threading
def serve(port):
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", port))
    server.listen(16)
    while True:
        connection, _ = server.accept()
        connection.close()
for port in sys.argv[1:]:
    threading.Thread(target=serve, args=(int(port),), daemon=True).start()
threading.Event().wait()'
in_ns "$NS_CTR" python3 -c "$LISTEN" 1883 8883 1884 &
PIDS+=($!)
in_ns "$NS_CLOUD" python3 -c "$LISTEN" 8883 1883 &
PIDS+=($!)
sleep 1

CONNECT='import socket, sys
try:
    socket.create_connection((sys.argv[2], int(sys.argv[3])), timeout=2, source_address=(sys.argv[1], 0)).close()
except OSError:
    sys.exit(1)'

check() {
  local wanted="$1" ns="$2" source="$3" target="$4" port="$5" what="$6" got
  if in_ns "$ns" python3 -c "$CONNECT" "$source" "$target" "$port"; then got=open; else got=closed; fi
  if [ "$got" = "$wanted" ]; then
    printf 'ok      %-6s %s\n' "$got" "$what"
  else
    printf 'FAILED  %-6s %s, wanted %s\n' "$got" "$what" "$wanted"
    FAILED=1
  fi
}

check open "$NS_LAN" 192.168.50.10 192.168.50.1 1883 "lan 192.168.50.10 -> 192.168.50.1:1883 broker"
check open "$NS_LAN" 192.168.50.10 192.168.50.1 8883 "lan 192.168.50.10 -> 192.168.50.1:8883 broker tls"
check open "$NS_VPN" 10.20.0.10 10.30.0.2 1883 "Monitoring 10.20.0.10 over wg0 -> 10.30.0.2:1883 (container 1884) monitor listener"
check closed "$NS_VPN" 10.30.0.1 10.30.0.2 1883 "other tunnel peer 10.30.0.1 over wg0 -> 10.30.0.2:1883 (1884)"
check closed "$NS_VPN" 10.20.0.10 192.168.50.1 1883 "Monitoring over wg0 -> 192.168.50.1:1883 broker, not from the field interface"
check closed "$NS_VPN" 10.20.0.10 192.168.50.1 8883 "Monitoring over wg0 -> 192.168.50.1:8883 broker tls"
check closed "$NS_LAN" 192.168.50.10 10.30.0.2 1883 "lan -> 10.30.0.2:1883 (1884) monitor listener"
check closed "$NS_CLOUD" "$CLOUD" 192.168.50.1 1883 "internet source $CLOUD via the gateway -> 192.168.50.1:1883"
check closed "$NS_CLOUD" "$CLOUD" 192.168.50.1 8883 "internet source $CLOUD via the gateway -> 192.168.50.1:8883"
check open "$NS_CTR" 172.30.4.2 "$CLOUD" 8883 "gateway container -> cloud broker $CLOUD:8883 through deny routed"
check closed "$NS_CTR" 172.30.4.2 "$CLOUD" 1883 "gateway container -> $CLOUD:1883, no route rule"

if [ "$FAILED" -ne 0 ]; then
  echo "netns firewall test: FAILED"
  in_ns "$NS_HUB" iptables -L -v -n
  exit 1
fi
echo "netns firewall test: all passed"
