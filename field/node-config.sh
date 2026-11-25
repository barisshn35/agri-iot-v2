#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

EXIT_RUNTIME=1
EXIT_USAGE=2
PUBLISH_TIMEOUT_S=10

usage() {
  cat >&2 <<'USAGE'
usage: node-config.sh <n1|n2> --arch <edge|fog|cloud> --tls <on|off> [--stimulus EPOCH:PERIOD_S:DRY_S:DRY_PCT:WET_PCT] [--run-id ID] [--dry-run]
       node-config.sh <n1|n2> --clear [--dry-run]
exit codes: 0 published, 1 publish failed, 2 invalid arguments
USAGE
}

fail_usage() {
  echo "error: $1" >&2
  usage
  exit "$EXIT_USAGE"
}

DEVICE="${1:-}"
[ $# -gt 0 ] && shift
case "$DEVICE" in
  n1|n2) ;;
  -h|--help) usage; exit 0 ;;
  *) fail_usage "the first argument must be n1 or n2" ;;
esac

ARCH=""
TLS=""
STIMULUS=""
RUN_ID=""
CLEAR=0
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --arch) ARCH="${2:-}"; [ $# -ge 2 ] || fail_usage "--arch needs a value"; shift 2 ;;
    --tls) TLS="${2:-}"; [ $# -ge 2 ] || fail_usage "--tls needs a value"; shift 2 ;;
    --stimulus) STIMULUS="${2:-}"; [ $# -ge 2 ] || fail_usage "--stimulus needs a value"; shift 2 ;;
    --run-id) RUN_ID="${2:-}"; [ $# -ge 2 ] || fail_usage "--run-id needs a value"; shift 2 ;;
    --clear) CLEAR=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) fail_usage "unknown argument $1" ;;
  esac
done

TOPIC="field/config/$DEVICE"

if [ "$CLEAR" -eq 1 ]; then
  [ -z "$ARCH$TLS$STIMULUS$RUN_ID" ] || fail_usage "--clear takes no other option"
  PUB_ARGS=(-r -n)
  PAYLOAD=""
  CFG=""
else
  case "$ARCH" in edge|fog|cloud) ;; *) fail_usage "--arch must be edge, fog or cloud" ;; esac
  case "$TLS" in on) TLS_JSON=true ;; off) TLS_JSON=false ;; *) fail_usage "--tls must be on or off" ;; esac
  [ -z "$RUN_ID" ] || [[ "$RUN_ID" =~ $RE_RUN_ID ]] || fail_usage "bad run id '$RUN_ID'"
  if [ -z "$STIMULUS" ]; then
    STIMULUS_JSON='{"on":false}'
  else
    IFS=: read -r EPOCH PERIOD DRY DRY_PCT WET_PCT EXTRA <<< "$STIMULUS"
    [ -z "${EXTRA:-}" ] || fail_usage "--stimulus has five fields"
    for value in "$EPOCH" "$PERIOD" "$DRY" "$DRY_PCT" "$WET_PCT"; do
      [[ "$value" =~ ^[0-9]{1,10}$ ]] || fail_usage "--stimulus fields are whole numbers"
    done
    [ "$EPOCH" -ge 1000000000 ] && [ "$EPOCH" -le 4294967295 ] || fail_usage "stimulus epoch out of range"
    [ "$PERIOD" -ge 20 ] && [ "$PERIOD" -le 3600 ] || fail_usage "stimulus period must be 20 to 3600 s"
    [ "$DRY" -gt 0 ] && [ "$DRY" -lt "$PERIOD" ] || fail_usage "stimulus dry time must be inside the period"
    [ "$DRY_PCT" -lt "$WET_PCT" ] && [ "$WET_PCT" -le 100 ] || fail_usage "stimulus needs dry_pct < wet_pct <= 100"
    STIMULUS_JSON="{\"on\":true,\"epoch\":$EPOCH,\"period_s\":$PERIOD,\"dry_s\":$DRY,\"dry_pct\":$DRY_PCT,\"wet_pct\":$WET_PCT}"
  fi
  BODY="\"arch\":\"$ARCH\",\"tls\":$TLS_JSON,\"stimulus\":$STIMULUS_JSON"
  CFG="$(printf '%s|%s|%s' "$DEVICE" "$RUN_ID" "$BODY" | sha256sum | cut -c1-12)"
  PAYLOAD="{\"cfg\":\"$CFG\",$BODY}"
  PUB_ARGS=(-r -m "$PAYLOAD")
fi

COMMAND=(mosquitto_pub -h 127.0.0.1 -p 1883 -q 1 -u hub -i "field-config-$DEVICE-$$" -t "$TOPIC" "${PUB_ARGS[@]}")

if [ "$DRY_RUN" -eq 1 ]; then
  printf '[dry-run]'
  printf ' %q' "${COMMAND[@]}"
  printf '\n'
else
  PASSWORD="$(env_value "$HUB_ENV_FILE" FIELD_STATUS_MQTT_PASSWORD)"
  [ -n "$PASSWORD" ] || { echo "error: FIELD_STATUS_MQTT_PASSWORD is empty in $HUB_ENV_FILE" >&2; exit "$EXIT_RUNTIME"; }
  MQTT_CONFIG_DIR="$(umask 077; mktemp -d)"
  trap 'rm -rf "$MQTT_CONFIG_DIR"' EXIT
  (umask 077; printf -- '-P %s\n' "$PASSWORD" > "$MQTT_CONFIG_DIR/mosquitto_pub")
  if ! XDG_CONFIG_HOME="$MQTT_CONFIG_DIR" timeout -k 1 "$PUBLISH_TIMEOUT_S" "${COMMAND[@]}" >/dev/null 2>&1; then
    echo "error: $TOPIC not published" >&2
    exit "$EXIT_RUNTIME"
  fi
fi

if [ "$CLEAR" -eq 1 ]; then
  printf 'device=%s cleared\n' "$DEVICE"
else
  printf 'device=%s cfg=%s\n' "$DEVICE" "$CFG"
  printf 'payload=%s\n' "$PAYLOAD"
fi
