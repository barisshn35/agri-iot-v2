#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

EXIT_RUNTIME=1
EXIT_USAGE=2
EXIT_ACTIVE=3
EXIT_RESTORE_FAILED=4
NFT_TABLE=agri_fault
NODE_TARGET=n2
PUBLISH_TIMEOUT_S=5
RESTORE_ATTEMPTS=3

usage() {
  cat >&2 <<'USAGE'
usage: fault.sh <wan|hub|node> <seconds|30s|2m|10m> [--cloud-address ADDR] [--cloud-port PORT] [--block-all] [--verify --node NAME=IP...] [--log FILE] [--dry-run]
exit codes: 0 done, 1 runtime failure, 2 invalid arguments, 3 fault active, 4 not restored, 129 HUP, 130 INT, 131 QUIT, 143 TERM
USAGE
}

parse_duration() {
  case "$1" in
    [1-9]|[1-9][0-9]|[1-9][0-9][0-9]|[1-9][0-9][0-9][0-9]) printf '%s\n' "$1" ;;
    30s) printf '30\n' ;;
    2m) printf '120\n' ;;
    10m) printf '600\n' ;;
    *) echo "error: duration must be whole seconds up to 9999, or 30s, 2m, 10m" >&2; exit "$EXIT_USAGE" ;;
  esac
}

KIND=""
DURATION_ARG=""
CLOUD_ADDRESS_ARG=""
CLOUD_PORT_ARG=""
DRY_RUN=0
BLOCK_ALL=0
VERIFY=0
NODES=()
VERIFY_TIMEOUT_S="${FAULT_VERIFY_TIMEOUT_S:-4}"
LOG_FILE="${FAULT_LOG:-/var/log/agri-iot/fault.log}"
STATE_DIR="${FAULT_STATE_DIR:-/run/agri-iot}"
while [ $# -gt 0 ]; do
  case "$1" in
    --cloud-address) CLOUD_ADDRESS_ARG="${2:?--cloud-address needs a value}"; shift 2 ;;
    --cloud-port) CLOUD_PORT_ARG="${2:?--cloud-port needs a value}"; shift 2 ;;
    --log) LOG_FILE="${2:?--log needs a value}"; shift 2 ;;
    --block-all) BLOCK_ALL=1; shift ;;
    --verify) VERIFY=1; shift ;;
    --node)
      [[ "${2:-}" =~ ^(n[0-9]+)=(.+)$ ]] && [[ "${BASH_REMATCH[2]}" =~ $RE_IPV4 ]] || { echo "error: --node needs NAME=IPv4, got '${2:-}'" >&2; exit "$EXIT_USAGE"; }
      NODES+=("$2")
      shift 2
      ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit "$EXIT_USAGE" ;;
    *)
      if [ -z "$KIND" ]; then
        KIND="$1"
      elif [ -z "$DURATION_ARG" ]; then
        DURATION_ARG="$1"
      else
        usage
        exit "$EXIT_USAGE"
      fi
      shift
      ;;
  esac
done
case "$KIND" in
  wan|hub|node) ;;
  *) echo "error: fault must be wan, hub or node" >&2; usage; exit "$EXIT_USAGE" ;;
esac
DURATION="$(parse_duration "$DURATION_ARG")"
if [ "$VERIFY" -eq 1 ] || [ "$BLOCK_ALL" -eq 1 ]; then
  [ "$KIND" = wan ] || { echo "error: --verify and --block-all are for the wan fault" >&2; exit "$EXIT_USAGE"; }
fi
if [ "$VERIFY" -eq 1 ] && [ "${#NODES[@]}" -eq 0 ]; then
  echo "error: --verify needs --node NAME=IP for every field node" >&2
  exit "$EXIT_USAGE"
fi
CLOUD_ADDRESS=""
CLOUD_PORT=""
if [ "$KIND" = wan ]; then
  CLOUD_ADDRESS="$(resolve_cloud_address "$CLOUD_ADDRESS_ARG")"
  CLOUD_PORT="$(resolve_cloud_port "$CLOUD_PORT_ARG")"
fi
[ "$DRY_RUN" -eq 1 ] || require_root

MARKER="$STATE_DIR/fault"
CUT_STARTED=0
CUT_DONE=0
RESTORE_DONE=0
RESTORE_FAILED=0
SLEEP_PID=""
PUBLISH_PID=""
MQTT_CONFIG_DIR=""

show() {
  printf '  would run:'
  printf ' %s' "$@"
  printf '\n'
}

cloud_tcp_state() {
  if timeout -k 1 "$VERIFY_TIMEOUT_S" bash -c 'exec 3<>"/dev/tcp/$1/$2"' cloud-check "$CLOUD_ADDRESS" "$CLOUD_PORT" 2>/dev/null; then
    printf 'open\n'
  else
    printf 'blocked\n'
  fi
}

connected_nodes() {
  local entry found=()
  for entry in "${NODES[@]}"; do
    if conntrack -L -p tcp -s "${entry#*=}" --state ESTABLISHED 2>/dev/null | grep -Eq 'dport=(1883|8883)( |$)'; then
      found+=("${entry%%=*}")
    fi
  done
  local IFS=,
  printf '%s\n' "${found[*]}"
}

verify() {
  local moment="$1" wanted="$2" state attempt
  [ "$VERIFY" -eq 1 ] || return 0
  if [ "$DRY_RUN" -eq 1 ]; then
    show verify "$moment" "cloud_tcp=$wanted" "$CLOUD_ADDRESS:$CLOUD_PORT" "${NODES[@]}"
    return 0
  fi
  state="$(cloud_tcp_state)"
  for (( attempt = 1; attempt < 3; attempt++ )); do
    [ "$state" != "$wanted" ] || break
    sleep 1
    state="$(cloud_tcp_state)"
  done
  printf 'verify moment=%s cloud_tcp=%s nodes=%s\n' "$moment" "$state" "$(connected_nodes)" || true
}

wan_ruleset() {
  if [ "$BLOCK_ALL" -eq 1 ]; then
    cat <<RULES
table inet $NFT_TABLE {
  chain forward {
    type filter hook forward priority -20; policy accept;
    ip daddr $CLOUD_ADDRESS drop
    ip saddr $CLOUD_ADDRESS drop
  }
  chain output {
    type filter hook output priority -20; policy accept;
    ip daddr $CLOUD_ADDRESS drop
  }
  chain input {
    type filter hook input priority -20; policy accept;
    ip saddr $CLOUD_ADDRESS drop
  }
}
RULES
    return 0
  fi
  cat <<RULES
table inet $NFT_TABLE {
  chain forward {
    type filter hook forward priority -20; policy accept;
    ip daddr $CLOUD_ADDRESS tcp dport $CLOUD_PORT drop
    ip saddr $CLOUD_ADDRESS tcp sport $CLOUD_PORT drop
  }
  chain output {
    type filter hook output priority -20; policy accept;
    ip daddr $CLOUD_ADDRESS tcp dport $CLOUD_PORT drop
  }
  chain input {
    type filter hook input priority -20; policy accept;
    ip saddr $CLOUD_ADDRESS tcp sport $CLOUD_PORT drop
  }
}
RULES
}

compose_hub() {
  if [ "$DRY_RUN" -eq 1 ]; then
    show bash "$COMPOSE_DIR/compose.sh" --vm hub "$@"
  else
    bash "$COMPOSE_DIR/compose.sh" --vm hub "$@"
  fi
}

clear_wan_table() {
  if nft list table inet "$NFT_TABLE" >/dev/null 2>&1; then
    nft delete table inet "$NFT_TABLE"
  fi
}

apply_fault() {
  case "$KIND" in
    wan)
      if [ "$DRY_RUN" -eq 1 ]; then
        show nft -f -
        wan_ruleset | sed 's/^/    /'
      else
        clear_wan_table
        wan_ruleset | nft -f -
      fi
      ;;
    hub)
      AGRI_ALL_PROFILES=1 compose_hub stop
      ;;
    node)
      echo "OPERATOR: cut the power of N2 now, for $DURATION s" >&2
      if [ "$DRY_RUN" -eq 0 ] && [ -t 0 ]; then
        echo "OPERATOR: press Enter when the power is off" >&2
        read -r _ || true
      fi
      ;;
  esac
}

lift_fault() {
  case "$KIND" in
    wan)
      if [ "$DRY_RUN" -eq 1 ]; then
        show nft delete table inet "$NFT_TABLE"
      else
        clear_wan_table
      fi
      ;;
    hub)
      compose_hub up -d --remove-orphans --wait --wait-timeout 120
      ;;
    node)
      echo "OPERATOR: restore the power of N2 now" >&2
      ;;
  esac
}

prepare_mqtt() {
  [ "$DRY_RUN" -eq 0 ] || return 0
  local password
  password="$(env_value "$HUB_ENV_FILE" FIELD_STATUS_MQTT_PASSWORD)"
  [ -n "$password" ] || return 0
  MQTT_CONFIG_DIR="$(umask 077; mktemp -d)"
  (umask 077; printf -- '-P %s\n' "$password" > "$MQTT_CONFIG_DIR/mosquitto_pub")
}

status_payload() {
  local state="$1" ts="$2" wan=up
  if [ "$KIND" = wan ] && [ "$state" = down ]; then
    wan=down
  fi
  if [ "$KIND" = node ]; then
    printf '{"node":"fieldfog","ts":%s,"wan_state":"%s","queue_len":0,"target":"%s"}' "$ts" "$wan" "$NODE_TARGET"
  else
    printf '{"node":"fieldfog","ts":%s,"wan_state":"%s","queue_len":0}' "$ts" "$wan"
  fi
}

publish_status() {
  local state="$1" ts="$2" payload
  payload="$(status_payload "$state" "$ts")"
  local command=(mosquitto_pub -h 127.0.0.1 -p 1883 -q 1 -u hub -i "fieldfog-fault-$$-$state" -t agri/status/fieldfog -m "$payload")
  if [ "$DRY_RUN" -eq 1 ]; then
    show "${command[@]}"
    return 0
  fi
  if ! XDG_CONFIG_HOME="${MQTT_CONFIG_DIR:-$HOME/.config}" timeout -k 1 "$PUBLISH_TIMEOUT_S" "${command[@]}" >/dev/null 2>&1; then
    echo "warning: agri/status/fieldfog not published, the log file has the event" >&2
  fi
}

record() {
  local state="$1" ts="$2"
  printf 'fault=%s state=%s ts=%s\n' "$KIND" "$state" "$ts" || true
  if [ "$DRY_RUN" -eq 0 ]; then
    { mkdir -p "$(dirname "$LOG_FILE")" && printf '%s fault=%s state=%s requested_s=%s pid=%s\n' "$ts" "$KIND" "$state" "$DURATION" "$$" >> "$LOG_FILE"; } 2>/dev/null \
      || echo "warning: cannot write $LOG_FILE" >&2
  fi
}

retry() {
  local attempt
  for (( attempt = 1; attempt <= RESTORE_ATTEMPTS; attempt++ )); do
    "$@" && return 0
    [ "$DRY_RUN" -eq 1 ] || sleep 1
  done
  return 1
}

restore() {
  trap '' INT TERM HUP QUIT
  [ "$RESTORE_DONE" -eq 0 ] || return 0
  RESTORE_DONE=1
  if [ -n "$SLEEP_PID" ]; then kill "$SLEEP_PID" 2>/dev/null || true; fi
  if [ "$CUT_STARTED" -eq 1 ]; then
    if ! retry lift_fault; then
      RESTORE_FAILED=1
      echo "error: the $KIND fault could not be restored" >&2
    fi
  fi
  if [ "$RESTORE_FAILED" -eq 0 ]; then
    [ "$DRY_RUN" -eq 1 ] || rm -f "$MARKER"
  fi
  if [ "$CUT_DONE" -eq 1 ] && [ "$RESTORE_FAILED" -eq 0 ]; then
    local ts
    ts="$(now_epoch)"
    record up "$ts"
    if [ -n "$PUBLISH_PID" ]; then wait "$PUBLISH_PID" 2>/dev/null || true; fi
    publish_status up "$ts"
    verify up open
  fi
  if [ -n "$MQTT_CONFIG_DIR" ]; then rm -rf "$MQTT_CONFIG_DIR"; fi
}

finish() {
  local code="$1"
  trap '' INT TERM HUP QUIT
  restore
  trap - EXIT
  [ "$RESTORE_FAILED" -eq 0 ] || code="$EXIT_RESTORE_FAILED"
  exit "$code"
}

create_marker() {
  [ "$DRY_RUN" -eq 0 ] || return 0
  mkdir -p "$STATE_DIR"
  if [ -f "$MARKER" ]; then
    local other
    other="$(sed -n 's/^pid=//p' "$MARKER")"
    if [ -n "$other" ] && kill -0 "$other" 2>/dev/null; then
      echo "error: a fault is active, pid $other" >&2
      exit "$EXIT_ACTIVE"
    fi
    echo "warning: removing the marker of a dead fault.sh" >&2
    rm -f "$MARKER"
  fi
  if ! (set -o noclobber; printf 'pid=%s\nfault=%s\n' "$$" "$KIND" > "$MARKER") 2>/dev/null; then
    echo "error: a fault is active" >&2
    exit "$EXIT_ACTIVE"
  fi
}

create_marker
trap '' PIPE
trap 'finish $?' EXIT
trap 'finish 130' INT
trap 'finish 143' TERM
trap 'finish 129' HUP
trap 'finish 131' QUIT
prepare_mqtt

CUT_STARTED=1
if ! apply_fault; then
  echo "error: the $KIND fault could not be applied" >&2
  finish "$EXIT_RUNTIME"
fi
CUT_DONE=1
TS="$(now_epoch)"
record down "$TS"
verify down blocked
if [ "$KIND" != hub ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    publish_status down "$TS"
  else
    publish_status down "$TS" &
    PUBLISH_PID=$!
  fi
fi
if [ "$DRY_RUN" -eq 1 ]; then
  show sleep "$DURATION"
else
  sleep "$DURATION" &
  SLEEP_PID=$!
  wait "$SLEEP_PID" || true
  SLEEP_PID=""
fi
finish 0
