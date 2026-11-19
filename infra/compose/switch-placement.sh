#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TABLE="$HERE/placement.tsv"
SYNC_TABLE="$HERE/placement-sync.tsv"
ALLOWED_SET=" NET_PROFILE EXPERIMENT_DEVICES DEVICES SENSOR_INTERVAL_S VSENSORS_MODE SEED DURATION_S RUN_ID TIME_SCALE SIM_START_HOUR JITTER RATE_SKEW ANOMALY_RATE ACK_DELAY_MS ACK_TIMEOUT_S GATEWAY_PUBLISHER DECISION_STORE_AND_FORWARD SF_MAX_MESSAGES SCAN_STATION SCAN_START SCAN_END REPLAY_DEVICE LOG_LEVEL DEVICE_FILTER UPSTREAM_SYNC SYNC_SUMMARY_S ANOMALY_MODE DECISION_MEM_LIMIT "

usage() {
  cat >&2 <<'USAGE'
usage: switch-placement.sh <edge|fog|cloud> [--vm edge|fog|cloud|hub] [--net-profile good|rural|poor|bad|clear]
                           [--gateway-publisher auto|sf_queue|direct] [--store-and-forward on|off]
                           [--set KEY=VALUE]... [--metrics] [--no-fleet] [--reset-state] [--no-up] [--no-infra] [--wait] [--dry-run]
USAGE
}

PLACEMENT=""
VM_ARG=""
NET_PROFILE=""
PUBLISHER=""
STORE_FORWARD=""
METRICS=0
NO_FLEET=0
RESET=0
NO_UP=0
NO_INFRA=0
WAIT=0
DRY_RUN=0
SETTINGS=()
UPSTREAM_SYNC=off
while [ $# -gt 0 ]; do
  case "$1" in
    --vm) VM_ARG="${2:?--vm needs a value}"; shift 2 ;;
    --net-profile) NET_PROFILE="${2:?--net-profile needs a value}"; shift 2 ;;
    --gateway-publisher) PUBLISHER="${2:?--gateway-publisher needs a value}"; shift 2 ;;
    --store-and-forward) STORE_FORWARD="${2:?--store-and-forward needs a value}"; shift 2 ;;
    --set) SETTINGS+=("${2:?--set needs KEY=VALUE}"); shift 2 ;;
    --metrics) METRICS=1; shift ;;
    --no-fleet) NO_FLEET=1; shift ;;
    --reset-state) RESET=1; shift ;;
    --no-up) NO_UP=1; shift ;;
    --no-infra) NO_INFRA=1; shift ;;
    --wait) WAIT=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) [ -z "$PLACEMENT" ] || { echo "error: only one placement" >&2; exit 2; }; PLACEMENT="$1"; shift ;;
  esac
done

case "$PLACEMENT" in
  edge|fog|cloud) ;;
  *) echo "error: placement must be edge, fog or cloud" >&2; usage; exit 2 ;;
esac
SOURCE="${VM_ARG:-${AGRI_VM:-$(hostname -s 2>/dev/null || hostname)}}"
case "$SOURCE" in
  edge|edge[0-9]*) VM=edge ;;
  fog|cloud|hub) VM="$SOURCE" ;;
  *) echo "error: cannot tell the VM role from '$SOURCE', use --vm edge|fog|cloud|hub" >&2; exit 2 ;;
esac
case "$NET_PROFILE" in
  ""|good|rural|poor|bad|clear) ;;
  *) echo "error: bad --net-profile $NET_PROFILE" >&2; exit 2 ;;
esac
case "$PUBLISHER" in
  ""|auto|sf_queue|direct) ;;
  *) echo "error: bad --gateway-publisher $PUBLISHER" >&2; exit 2 ;;
esac
case "$STORE_FORWARD" in
  ""|on|off) ;;
  *) echo "error: bad --store-and-forward $STORE_FORWARD" >&2; exit 2 ;;
esac
for setting in "${SETTINGS[@]+"${SETTINGS[@]}"}"; do
  key="${setting%%=*}"
  value="${setting#*=}"
  case "$ALLOWED_SET" in
    *" $key "*) ;;
    *) echo "error: --set does not accept '$key'" >&2; exit 2 ;;
  esac
  [ "$setting" != "$key" ] || { echo "error: --set needs KEY=VALUE, got '$setting'" >&2; exit 2; }
  [[ "$value" =~ ^[A-Za-z0-9_.:,*/-]*$ ]] || { echo "error: bad value for $key" >&2; exit 2; }
  if [ "$key" = UPSTREAM_SYNC ]; then
    case "$value" in
      on|off) UPSTREAM_SYNC="$value" ;;
      *) echo "error: UPSTREAM_SYNC must be on or off" >&2; exit 2 ;;
    esac
  fi
  if [ "$key" = ANOMALY_MODE ]; then
    case "$value" in
      thread|process) ;;
      *) echo "error: ANOMALY_MODE must be thread or process" >&2; exit 2 ;;
    esac
  fi
  if [ "$key" = DECISION_MEM_LIMIT ] && ! [[ "$value" =~ ^[1-9][0-9]*[kmg]$ ]]; then
    echo "error: DECISION_MEM_LIMIT must be a size such as 320m" >&2; exit 2
  fi
done
[ -f "$TABLE" ] || { echo "error: $TABLE not found" >&2; exit 2; }

services_of() {
  local wanted_placement="$1" wanted_vm="$2" table="${3:-$TABLE}" placement vm services
  while IFS=$'\t' read -r placement vm services; do
    if [ "$placement" = "$wanted_placement" ] && [ "$vm" = "$wanted_vm" ]; then
      printf '%s\n' "$services"
      return 0
    fi
  done < "$table"
  return 1
}

WANTED="$(services_of "$PLACEMENT" "$VM")" || { echo "error: no row for $PLACEMENT and $VM in $TABLE" >&2; exit 2; }
if [ "$UPSTREAM_SYNC" = on ] && [ -f "$SYNC_TABLE" ]; then
  for service in $(services_of "$PLACEMENT" "$VM" "$SYNC_TABLE" || true); do
    case " $WANTED " in
      *" $service "*) ;;
      *) WANTED="$WANTED $service" ;;
    esac
  done
fi
ALL_SERVICES=""
for candidate in edge fog cloud; do
  row="$(services_of "$candidate" "$VM")" || continue
  for service in $row; do
    case " $ALL_SERVICES " in
      *" $service "*) ;;
      *) ALL_SERVICES="$ALL_SERVICES $service" ;;
    esac
  done
done
PROFILES=""
UP_LIST=""
DOWN_LIST=""
for service in $ALL_SERVICES; do
  active=0
  case " $WANTED " in
    *" $service "*) active=1 ;;
  esac
  if [ "$service" = vsensors ] && [ "$NO_FLEET" -eq 1 ]; then
    active=0
  fi
  if [ "$active" -eq 1 ]; then
    UP_LIST="$UP_LIST $service"
    if [ "$service" != mosquitto ]; then
      PROFILES="${PROFILES:+$PROFILES,}$service"
    fi
  elif [ "$service" != mosquitto ]; then
    DOWN_LIST="$DOWN_LIST $service"
  fi
done
if [ "$METRICS" -eq 1 ]; then
  PROFILES="${PROFILES:+$PROFILES,}metrics"
fi

ENV_FILE="$HERE/$VM/placement.env"
write_env() {
  {
    echo "PLACEMENT=$PLACEMENT"
    echo "AGRI_COMPOSE_PROFILES=$PROFILES"
    [ -z "$NET_PROFILE" ] || echo "NET_PROFILE=$NET_PROFILE"
    [ -z "$PUBLISHER" ] || echo "GATEWAY_PUBLISHER=$PUBLISHER"
    [ -z "$STORE_FORWARD" ] || echo "DECISION_STORE_AND_FORWARD=$STORE_FORWARD"
    local setting
    for setting in "${SETTINGS[@]+"${SETTINGS[@]}"}"; do
      echo "$setting"
    done
  } > "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
}

compose() {
  if [ "$DRY_RUN" -eq 1 ]; then
    bash "$HERE/compose.sh" --vm "$VM" --dry-run "$@" 2>/dev/null | sed 's/^/  would run: /'
  else
    bash "$HERE/compose.sh" --vm "$VM" "$@"
  fi
}

compose_only() {
  local profiles="$1"
  shift
  if [ "$DRY_RUN" -eq 1 ]; then
    AGRI_PROFILES="$profiles" bash "$HERE/compose.sh" --vm "$VM" --dry-run "$@" 2>/dev/null | sed 's/^/  would run: /'
  else
    AGRI_PROFILES="$profiles" bash "$HERE/compose.sh" --vm "$VM" "$@"
  fi
}

echo "$VM -> PLACEMENT=$PLACEMENT"
echo "  up:      ${UP_LIST:- (none)}"
echo "  down:    ${DOWN_LIST:- (none)}"
echo "  profiles: ${PROFILES:-(none)}"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "  would write $ENV_FILE"
else
  write_env
fi

STACK_FILE="$HERE/$VM/docker-compose.yml"
INFRA=""
for service in mosquitto mosquitto-exporter cadvisor; do
  if grep -q "^  $service:" "$STACK_FILE"; then
    INFRA="$INFRA $service"
  fi
done
ARCH_ALL=""
for service in $ALL_SERVICES; do
  [ "$service" = mosquitto ] || ARCH_ALL="$ARCH_ALL $service"
done
START_LIST=""
for service in $UP_LIST; do
  [ "$service" = mosquitto ] || START_LIST="$START_LIST $service"
done

profiles_of() {
  echo "$@" | tr -s ' ' ',' | sed 's/^,//; s/,$//'
}

remove_services() {
  [ $# -gt 0 ] || return 0
  compose_only "$(profiles_of "$@")" rm --stop --force "$@"
}

remove_volumes() {
  local service volume
  for service in "$@"; do
    volume="$service-data"
    grep -q "^  $volume:" "$STACK_FILE" || continue
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "  would run: docker volume rm -f agri-${VM}_$volume"
    else
      docker volume rm -f "agri-${VM}_$volume" >/dev/null
    fi
  done
}

if [ "$RESET" -eq 1 ]; then
  echo "  reset: removes$ARCH_ALL, their /data volumes and labels.csv; infrastructure untouched"
  remove_services $ARCH_ALL
  remove_volumes $ARCH_ALL
  case " $ALL_SERVICES " in
    *" vsensors "*) compose_only vsensors run --rm --no-deps -T --entrypoint rm vsensors -f /data/labels.csv ;;
  esac
elif [ -n "$DOWN_LIST" ]; then
  echo "  remove: $DOWN_LIST"
  remove_services $DOWN_LIST
fi
if [ "$NO_UP" -eq 0 ]; then
  WAIT_ARGS=()
  if [ "$WAIT" -eq 1 ]; then
    WAIT_ARGS=(--wait --wait-timeout 120)
  fi
  if [ "$NO_INFRA" -eq 0 ] && [ -n "$INFRA" ]; then
    compose_only metrics up -d --no-recreate "${WAIT_ARGS[@]+"${WAIT_ARGS[@]}"}" $INFRA
  fi
  if [ -n "$START_LIST" ]; then
    compose_only "$(profiles_of $START_LIST)" up -d --no-deps "${WAIT_ARGS[@]+"${WAIT_ARGS[@]}"}" $START_LIST
  fi
fi
echo "done"
