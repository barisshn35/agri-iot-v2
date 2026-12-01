#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

NFT_TABLE=agri_wan_counter
HEADER="run_id,start_ts,stop_ts,cloud_address,cloud_port,cloud_tx_bytes,cloud_rx_bytes,cloud_tx_packets,cloud_rx_packets,messages,mgmt_bytes"
NODE_HEADER="node_tx_bytes,node_rx_bytes,node_tx_packets,node_rx_packets"
METRICS_READ='import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:9110/metrics", timeout=5).read().decode())'

usage() {
  cat >&2 <<'USAGE'
usage: wan-counter.sh start <run_id> [--force] [--cloud-address ADDR] [--cloud-port PORT] [--wg-port PORT] [--node NAME=IP]... [--dir DIR] [--dry-run]
       wan-counter.sh stop <run_id> [--dir DIR] [--dry-run]
USAGE
}

COMMAND=""
RUN_ID=""
FORCE=0
CLOUD_ADDRESS_ARG=""
CLOUD_PORT_ARG=""
WG_PORT="${WG_PORT:-51820}"
OUT_DIR="$FIELD_DATA_DIR/wan-counter"
DRY_RUN=0
NODES=()
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1; shift ;;
    --cloud-address) CLOUD_ADDRESS_ARG="${2:?--cloud-address needs a value}"; shift 2 ;;
    --cloud-port) CLOUD_PORT_ARG="${2:?--cloud-port needs a value}"; shift 2 ;;
    --wg-port) WG_PORT="${2:?--wg-port needs a value}"; shift 2 ;;
    --dir) OUT_DIR="${2:?--dir needs a value}"; shift 2 ;;
    --node)
      [[ "${2:-}" =~ ^n[0-9]+=(.+)$ ]] && [[ "${BASH_REMATCH[1]}" =~ $RE_IPV4 ]] || { echo "error: --node needs NAME=IPv4, got '${2:-}'" >&2; exit 2; }
      NODES+=("${2#*=}")
      shift 2
      ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *)
      if [ -z "$COMMAND" ]; then
        COMMAND="$1"
      elif [ -z "$RUN_ID" ]; then
        RUN_ID="$1"
      else
        usage
        exit 2
      fi
      shift
      ;;
  esac
done
case "$COMMAND" in
  start|stop) ;;
  *) usage; exit 2 ;;
esac
[[ "$RUN_ID" =~ $RE_RUN_ID ]] || { echo "error: bad run id '$RUN_ID'" >&2; exit 2; }
[[ "$WG_PORT" =~ $RE_PORT ]] || { echo "error: bad WireGuard port" >&2; exit 2; }
ACTIVE_FILE="$OUT_DIR/.active"

ruleset() {
  local counters="" forward="" output="" input="" elements
  if [ "${#NODES[@]}" -gt 0 ]; then
    elements="$(printf '%s, ' "${NODES[@]}")"
    elements="${elements%, }"
    counters="
  counter node_tx { }
  counter node_rx { }
  set field_nodes { type ipv4_addr; elements = { $elements } }"
    forward="
    ip daddr @field_nodes counter name node_tx
    ip saddr @field_nodes counter name node_rx"
    output="
    ip daddr @field_nodes counter name node_tx"
    input="
    ip saddr @field_nodes counter name node_rx"
  fi
  cat <<RULES
table inet $NFT_TABLE {
  counter cloud_tx { }
  counter cloud_rx { }
  counter mgmt_tx { }
  counter mgmt_rx { }$counters
  chain forward {
    type filter hook forward priority -10; policy accept;
    ip daddr $CLOUD_ADDRESS tcp dport $CLOUD_PORT counter name cloud_tx
    ip saddr $CLOUD_ADDRESS tcp sport $CLOUD_PORT counter name cloud_rx$forward
  }
  chain output {
    type filter hook output priority -10; policy accept;
    ip daddr $CLOUD_ADDRESS tcp dport $CLOUD_PORT counter name cloud_tx
    udp dport $WG_PORT counter name mgmt_tx$output
  }
  chain input {
    type filter hook input priority -10; policy accept;
    ip saddr $CLOUD_ADDRESS tcp sport $CLOUD_PORT counter name cloud_rx
    udp sport $WG_PORT counter name mgmt_rx$input
  }
}
RULES
}

read_counter() {
  local values
  values="$(nft list counter inet "$NFT_TABLE" "$1" | sed -n 's/.*packets \([0-9][0-9]*\) bytes \([0-9][0-9]*\).*/\1 \2/p' | head -n 1)"
  [ -n "$values" ] || { echo "error: cannot read counter $1" >&2; return 1; }
  printf '%s\n' "$values"
}

routed_messages() {
  local placement
  placement="$(env_value "$COMPOSE_DIR/hub/placement.env" PLACEMENT)"
  if [ "$placement" != cloud ]; then
    printf '0\n'
    return 0
  fi
  local text
  text="$(AGRI_ALL_PROFILES=1 bash "$COMPOSE_DIR/compose.sh" --vm hub exec -T gateway python -c "$METRICS_READ" 2>/dev/null)" || return 0
  printf '%s\n' "$text" | awk '/^gw_routed_messages_total\{/ && !/outcome="lost"/ {sum += $NF} END {printf "%d\n", sum}'
}

start_counter() {
  CLOUD_ADDRESS="$(resolve_cloud_address "$CLOUD_ADDRESS_ARG")"
  CLOUD_PORT="$(resolve_cloud_port "$CLOUD_PORT_ARG")"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "would load nftables table $NFT_TABLE and write $ACTIVE_FILE"
    ruleset | sed 's/^/    /'
    return 0
  fi
  require_root
  mkdir -p "$OUT_DIR"
  if [ -f "$ACTIVE_FILE" ] && [ "$FORCE" -eq 0 ]; then
    echo "error: a counter is running for $(sed -n 's/^run_id=//p' "$ACTIVE_FILE"), stop it or use --force" >&2
    exit 3
  fi
  if nft list table inet "$NFT_TABLE" >/dev/null 2>&1; then
    nft delete table inet "$NFT_TABLE"
  fi
  ruleset | nft -f -
  {
    echo "run_id=$RUN_ID"
    echo "start_ts=$(now_epoch)"
    echo "cloud_address=$CLOUD_ADDRESS"
    echo "cloud_port=$CLOUD_PORT"
    echo "messages=$(routed_messages)"
    if [ "${#NODES[@]}" -gt 0 ]; then
      echo "nodes=${NODES[*]}"
    fi
  } > "$ACTIVE_FILE.tmp"
  mv "$ACTIVE_FILE.tmp" "$ACTIVE_FILE"
  if [ "${#NODES[@]}" -gt 0 ]; then
    echo "counting Cloud $CLOUD_ADDRESS:$CLOUD_PORT, tunnel UDP $WG_PORT and the field nodes ${NODES[*]} for $RUN_ID"
  else
    echo "counting Cloud $CLOUD_ADDRESS:$CLOUD_PORT and tunnel UDP $WG_PORT for $RUN_ID"
  fi
}

stop_counter() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "would read the counters, delete table $NFT_TABLE and write $OUT_DIR/$RUN_ID.csv"
    echo "$HEADER"
    return 0
  fi
  require_root
  [ -f "$ACTIVE_FILE" ] || { echo "error: no counter is running" >&2; exit 1; }
  local active_run
  active_run="$(env_value "$ACTIVE_FILE" run_id)"
  [ "$active_run" = "$RUN_ID" ] || { echo "error: the running counter belongs to $active_run" >&2; exit 1; }
  local stop_ts tx rx mgmt_tx mgmt_rx
  stop_ts="$(now_epoch)"
  tx="$(read_counter cloud_tx)"
  rx="$(read_counter cloud_rx)"
  mgmt_tx="$(read_counter mgmt_tx)"
  mgmt_rx="$(read_counter mgmt_rx)"
  local start_messages stop_messages messages=""
  start_messages="$(env_value "$ACTIVE_FILE" messages)"
  stop_messages="$(routed_messages)"
  if [[ "$start_messages" =~ ^[0-9]+$ ]] && [[ "$stop_messages" =~ ^[0-9]+$ ]] && [ "$stop_messages" -ge "$start_messages" ]; then
    messages=$(( stop_messages - start_messages ))
  else
    echo "warning: the gateway counter went backwards or is unreadable, messages left empty" >&2
  fi
  local row header="$HEADER" counted_nodes
  row="$RUN_ID,$(env_value "$ACTIVE_FILE" start_ts),$stop_ts,$(env_value "$ACTIVE_FILE" cloud_address),$(env_value "$ACTIVE_FILE" cloud_port)"
  row="$row,${tx#* },${rx#* },${tx% *},${rx% *},$messages,$(( ${mgmt_tx#* } + ${mgmt_rx#* } ))"
  counted_nodes="$(env_value "$ACTIVE_FILE" nodes)"
  if [ -n "$counted_nodes" ]; then
    local node_tx node_rx
    node_tx="$(read_counter node_tx)"
    node_rx="$(read_counter node_rx)"
    header="$header,$NODE_HEADER"
    row="$row,${node_tx#* },${node_rx#* },${node_tx% *},${node_rx% *}"
  fi
  printf '%s\n%s\n' "$header" "$row" > "$OUT_DIR/$RUN_ID.csv.tmp"
  chmod 0644 "$OUT_DIR/$RUN_ID.csv.tmp"
  mv "$OUT_DIR/$RUN_ID.csv.tmp" "$OUT_DIR/$RUN_ID.csv"
  nft delete table inet "$NFT_TABLE"
  rm -f "$ACTIVE_FILE"
  printf '%s\n%s\n' "$header" "$row"
}

if [ "$COMMAND" = start ]; then
  start_counter
else
  stop_counter
fi
