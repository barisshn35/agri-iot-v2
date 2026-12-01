#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

usage() {
  cat >&2 <<'USAGE'
usage: soak.sh [--hours 8-10] [--interval-s 60] [--out DIR] [--mqtt-host IP] [--mqtt-port PORT] [--mqtt-user NAME] --mqtt-password-file FILE [--no-ap] [--dry-run]
The defaults subscribe as monitor to the monitor listener 10.30.0.2:1883, the only listener whose user may read agri/status/+.
Idle soak test on the hub: node heartbeats, chrony offset, MikroTik reachability and hub power, then a one-page report.
USAGE
}

HOURS=9
INTERVAL_S=60
OUT_DIR=""
MQTT_HOST=10.30.0.2
MQTT_PORT=1883
MQTT_USER=monitor
MQTT_PASSWORD_FILE=""
CHECK_AP=1
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --hours) HOURS="${2:?--hours needs a value}"; shift 2 ;;
    --interval-s) INTERVAL_S="${2:?--interval-s needs a value}"; shift 2 ;;
    --out) OUT_DIR="${2:?--out needs a value}"; shift 2 ;;
    --mqtt-host) MQTT_HOST="${2:?--mqtt-host needs a value}"; shift 2 ;;
    --mqtt-port) MQTT_PORT="${2:?--mqtt-port needs a value}"; shift 2 ;;
    --mqtt-user) MQTT_USER="${2:?--mqtt-user needs a value}"; shift 2 ;;
    --mqtt-password-file) MQTT_PASSWORD_FILE="${2:?--mqtt-password-file needs a value}"; shift 2 ;;
    --no-ap) CHECK_AP=0; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done
[[ "$HOURS" =~ ^[0-9]+(\.[0-9]+)?$ ]] && awk -v h="$HOURS" 'BEGIN { exit !(h > 0 && h <= 24) }' || { echo "error: --hours must be above 0 and at most 24" >&2; exit 2; }
[[ "$INTERVAL_S" =~ ^[0-9]+$ ]] && [ "$INTERVAL_S" -ge 5 ] && [ "$INTERVAL_S" -le 600 ] || { echo "error: --interval-s must be 5 to 600" >&2; exit 2; }
[[ "$MQTT_HOST" =~ $RE_IPV4 ]] || { echo "error: --mqtt-host must be an IPv4 address" >&2; exit 2; }
[[ "$MQTT_PORT" =~ $RE_PORT ]] || { echo "error: bad --mqtt-port" >&2; exit 2; }
[[ "$MQTT_USER" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || { echo "error: bad --mqtt-user" >&2; exit 2; }
if [ "$DRY_RUN" -eq 0 ]; then
  [ -r "$MQTT_PASSWORD_FILE" ] || { echo "error: give --mqtt-password-file, a file with the broker password of --mqtt-user" >&2; exit 2; }
fi
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR="${OUT_DIR:-$HOME/agri-soak/$STAMP}"
SECONDS_TOTAL="$(awk -v h="$HOURS" 'BEGIN { printf "%d", h * 3600 }')"
RUN_ID="soak-$STAMP"

if [ "$DRY_RUN" -eq 1 ]; then
  echo "would write to $OUT_DIR for $SECONDS_TOTAL s, one sample every $INTERVAL_S s"
  echo "would run: mosquitto_sub -h $MQTT_HOST -p $MQTT_PORT -u $MQTT_USER -t agri/status/+ -v -F '%U %t %p'"
  echo "would run: python3 $FIELD_DIR/hub-power.py record --run-id $RUN_ID --seconds $SECONDS_TOTAL"
  echo "would sample: chronyc -c tracking$([ "$CHECK_AP" -eq 1 ] && printf ', bash %s/ap-mikrotik.sh ready, bash %s/ap-mikrotik.sh stations' "$FIELD_DIR" "$FIELD_DIR")"
  echo "would write: $OUT_DIR/report.md with python3 $FIELD_DIR/soak_report.py $OUT_DIR"
  exit 0
fi

mkdir -p "$OUT_DIR"
CONFIG_DIR="$(umask 077; mktemp -d)"
PIDS=()
cleanup() {
  local pid
  for pid in "${PIDS[@]+"${PIDS[@]}"}"; do kill "$pid" 2>/dev/null || true; done
  rm -rf "$CONFIG_DIR"
}
trap cleanup EXIT
(umask 077; printf -- '-P %s\n' "$(head -n 1 "$MQTT_PASSWORD_FILE" | tr -d '\r')" > "$CONFIG_DIR/mosquitto_sub")

{
  echo "started=$(now_epoch)"
  echo "hours=$HOURS"
  echo "interval_s=$INTERVAL_S"
  echo "run_id=$RUN_ID"
  echo "check_ap=$CHECK_AP"
  echo "hostname=$(hostname)"
} > "$OUT_DIR/soak.env"

XDG_CONFIG_HOME="$CONFIG_DIR" mosquitto_sub -h "$MQTT_HOST" -p "$MQTT_PORT" -u "$MQTT_USER" -i "soak-$$" -t 'agri/status/+' -v -F '%U %t %p' >> "$OUT_DIR/status.log" 2>> "$OUT_DIR/mqtt.err" &
PIDS+=($!)
HUB_POWER_DIR="$OUT_DIR" python3 "$FIELD_DIR/hub-power.py" record --run-id "$RUN_ID" --seconds "$SECONDS_TOTAL" > "$OUT_DIR/hub-power.out" 2>&1 &
PIDS+=($!)
POWER_PID=$!

echo "ts,chrony_offset_ms,chrony_leap,ap_rc,ap_wlan_running,stations_rc,stations" > "$OUT_DIR/samples.csv"
END=$(( $(date +%s) + SECONDS_TOTAL ))
while [ "$(date +%s)" -lt "$END" ]; do
  ts="$(now_epoch)"
  tracking="$(chronyc -c tracking 2>/dev/null || true)"
  offset="$(printf '%s\n' "$tracking" | awk -F, 'NF > 6 { printf "%.3f", $5 * 1000 }')"
  leap="$(printf '%s\n' "$tracking" | awk -F, 'NF > 13 { print $14 }')"
  ap_rc=""; running=""; stations_rc=""; stations=""
  if [ "$CHECK_AP" -eq 1 ]; then
    set +e
    ready="$(bash "$FIELD_DIR/ap-mikrotik.sh" ready 2>/dev/null)"; ap_rc=$?
    table="$(bash "$FIELD_DIR/ap-mikrotik.sh" stations 2>/dev/null)"; stations_rc=$?
    set -e
    running="$(printf '%s\n' "$ready" | sed -n 's/^wlan_running=//p')"
    stations="$(printf '%s\n' "$table" | grep -c 'mac-address=' || true)"
  fi
  printf '%s,%s,%s,%s,%s,%s,%s\n' "$ts" "$offset" "$leap" "$ap_rc" "$running" "$stations_rc" "$stations" >> "$OUT_DIR/samples.csv"
  sleep "$INTERVAL_S"
done
echo "ended=$(now_epoch)" >> "$OUT_DIR/soak.env"
wait "$POWER_PID" 2>/dev/null || true
python3 "$FIELD_DIR/soak_report.py" "$OUT_DIR" | tee "$OUT_DIR/report.md"
