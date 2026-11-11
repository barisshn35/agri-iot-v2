#!/usr/bin/env bash
source "$(dirname "$(readlink -f "$0")")/lib/common.sh"

EXIT_RESTORE_FAILED=4
RESTORE_ATTEMPTS=3

usage() {
  cat <<TEXT
Usage: $PROG [--dry-run] [--config FILE] [--profiles FILE] <seconds> [link|loss]

Cuts wan-b for <seconds> and restores it, also on INT, TERM, HUP and QUIT.
  link  ip link set down, then up (default)
  loss  netem loss 100%, then the saved profile
Publishes agri/status/router when the link goes down and when it is back.
A publish failure never changes the outage or the exit code.
Exit codes: 0 done, 1 runtime failure, 2 invalid arguments, 3 outage active,
4 link or profile not restored, 129 HUP, 130 INT, 131 QUIT, 143 TERM.
TEXT
}

load_mqtt_env() {
  MQTT_HOST="" MQTT_PORT="" MQTT_USER="" MQTT_PASSWORD="" MQTT_TLS=off MQTT_CA_FILE=""
  if [[ -r $MQTT_ENV ]]; then
    load_kv_file "$MQTT_ENV" MQTT_HOST MQTT_PORT MQTT_USER MQTT_PASSWORD MQTT_TLS MQTT_CA_FILE
  fi
  need '^(on|off)$' "$MQTT_TLS" MQTT_TLS
  if [[ -z $MQTT_HOST ]]; then
    warn "MQTT_HOST is not set in $MQTT_ENV: agri/status/router will not be published"
    return 0
  fi
  need "$RE_HOST" "$MQTT_HOST" MQTT_HOST
  if [[ $MQTT_TLS == on ]]; then
    [[ -n $MQTT_CA_FILE ]] || die "MQTT_TLS=on needs MQTT_CA_FILE"
    need "$RE_PATH" "$MQTT_CA_FILE" MQTT_CA_FILE
    MQTT_PORT=${MQTT_PORT:-8883}
  fi
  MQTT_PORT=${MQTT_PORT:-1883}
  need "$RE_PORT" "$MQTT_PORT" MQTT_PORT
  [[ -z $MQTT_USER ]] || need "$RE_ID" "$MQTT_USER" MQTT_USER
}

prepare_mqtt_password() {
  [[ -n $MQTT_HOST && -n $MQTT_PASSWORD && $DRY_RUN != 1 ]] || return 0
  MQTT_CONFIG_DIR=$(umask 077; mktemp -d)
  (umask 077; printf -- '-P %s\n' "$MQTT_PASSWORD" > "$MQTT_CONFIG_DIR/mosquitto_pub")
  export XDG_CONFIG_HOME=$MQTT_CONFIG_DIR
}

publish_status() {
  local state=$1 ts=$2 payload
  [[ -n $MQTT_HOST ]] || return 0
  printf -v payload '{"node":"router","ts":%s,"wan_state":"%s","queue_len":0}' "$ts" "$state"
  local cmd=(timeout -k 1 "$MQTT_PUBLISH_TIMEOUT_S" mosquitto_pub -h "$MQTT_HOST" -p "$MQTT_PORT" -q 1
             -i "router-outage-$$-$state" -t agri/status/router -m "$payload")
  if [[ -n $MQTT_USER ]]; then cmd+=(-u "$MQTT_USER"); fi
  if [[ $MQTT_TLS == on ]]; then cmd+=(--cafile "$MQTT_CA_FILE"); fi
  run_ok "${cmd[@]}"
}

report_event() {
  [[ $DRY_RUN == 1 ]] || printf 'wan_state=%s ts=%s\n' "$1" "$2" || true
}

cut_link() {
  if [[ $MODE == link ]]; then
    run ip link set dev "$IFACE" down
  else
    run_quiet tc qdisc del dev "$IFACE" root
    forget_netem "$IFACE"
    run tc qdisc add dev "$IFACE" root netem loss 100%
  fi
}

retry() {
  local attempt
  for (( attempt = 1; attempt <= RESTORE_ATTEMPTS; attempt++ )); do
    "$@" && return 0
    [[ $DRY_RUN == 1 ]] || sleep 1
  done
  return 1
}

restore() {
  trap '' INT TERM HUP QUIT
  [[ $RESTORE_DONE == 0 ]] || return 0
  RESTORE_DONE=1
  if [[ -n $SLEEP_PID ]]; then kill "$SLEEP_PID" 2>/dev/null || true; fi
  local link_back=1 ts
  if [[ $CUT_STARTED == 1 ]]; then
    if [[ $MODE == link ]]; then
      if ! retry run ip link set dev "$IFACE" up; then
        link_back=0
        RESTORE_FAILED=1
        warn "cannot bring $IFACE up"
      fi
    fi
    if ! retry apply_profile "$IFACE" "$RESTORE_PROFILE"; then
      RESTORE_FAILED=1
      warn "cannot restore profile $RESTORE_PROFILE on $IFACE"
    fi
  fi
  if [[ $RESTORE_FAILED == 0 && $DRY_RUN != 1 ]]; then rm -f "$STATE_DIR/outage"; fi
  if [[ $CUT_STARTED == 1 && $CUT_FAILED == 0 && $link_back == 1 ]]; then
    ts=$(now_epoch)
    report_event up "$ts"
    if [[ -n $DOWN_PUBLISH_PID ]]; then wait "$DOWN_PUBLISH_PID" 2>/dev/null || true; fi
    publish_status up "$ts"
    log "$IFACE restored, profile $RESTORE_PROFILE"
  fi
  if [[ -n $MQTT_CONFIG_DIR ]]; then rm -rf "$MQTT_CONFIG_DIR"; fi
}

finish() {
  local code=$1
  trap '' INT TERM HUP QUIT
  restore
  trap - EXIT
  if [[ $RESTORE_FAILED == 1 ]]; then code=$EXIT_RESTORE_FAILED; fi
  exit "$code"
}

on_signal() {
  trap '' INT TERM HUP QUIT
  log "caught signal, restoring $IFACE"
  finish "$1"
}

create_marker() {
  [[ $DRY_RUN != 1 ]] || return 0
  mkdir -p "$STATE_DIR"
  if ! (set -o noclobber; printf '%s %s %s\n' "$$" "$MODE" "$IFACE" > "$STATE_DIR/outage") 2>/dev/null; then
    die "an outage is active" "$EXIT_OUTAGE_ACTIVE"
  fi
}

wait_for_duration() {
  if [[ $DRY_RUN == 1 ]]; then
    format_command sleep "$DURATION"
    return 0
  fi
  sleep "$DURATION" &
  SLEEP_PID=$!
  wait "$SLEEP_PID" || true
  SLEEP_PID=""
}

main() {
  local positional=()
  while (( $# > 0 )); do
    case $1 in
      --dry-run) DRY_RUN=1 ;;
      --config) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; ROUTER_CONF=$2; shift ;;
      --profiles) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; PROFILES_CONF=$2; shift ;;
      -h|--help) usage; exit 0 ;;
      -*) usage >&2; exit "$EXIT_USAGE" ;;
      *) positional+=("$1") ;;
    esac
    shift
  done
  (( ${#positional[@]} >= 1 && ${#positional[@]} <= 2 )) || { usage >&2; exit "$EXIT_USAGE"; }
  [[ ${positional[0]} =~ ^[1-9][0-9]{0,8}$ ]] || die "invalid seconds: $(printf '%q' "${positional[0]}")"
  DURATION=${positional[0]}
  MODE=${positional[1]:-link}
  [[ $MODE == link || $MODE == loss ]] || die "invalid mode: $(printf '%q' "$MODE")"

  load_config
  load_profiles
  load_mqtt_env
  require_root
  resolve_wan_ifaces
  IFACE=$WAN_B_IF
  check_outage_marker
  saved_profile
  RESTORE_PROFILE=$PROFILE

  RESTORE_DONE=0 RESTORE_FAILED=0 CUT_STARTED=0 CUT_FAILED=0
  SLEEP_PID="" DOWN_PUBLISH_PID="" MQTT_CONFIG_DIR=""
  create_marker
  trap '' PIPE
  trap 'finish $?' EXIT
  trap 'on_signal 130' INT
  trap 'on_signal 143' TERM
  trap 'on_signal 129' HUP
  trap 'on_signal 131' QUIT
  prepare_mqtt_password

  log "cutting $IFACE for ${DURATION}s, mode $MODE, restore profile $RESTORE_PROFILE"
  CUT_STARTED=1
  if ! cut_link; then
    CUT_FAILED=1
    log "cannot cut $IFACE"
    finish "$EXIT_RUNTIME"
  fi
  local ts
  ts=$(now_epoch)
  report_event down "$ts"
  if [[ $DRY_RUN == 1 ]]; then
    publish_status down "$ts"
  else
    publish_status down "$ts" &
    DOWN_PUBLISH_PID=$!
  fi
  wait_for_duration
  finish 0
}

main "$@"
