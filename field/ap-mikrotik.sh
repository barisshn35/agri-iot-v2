#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

EXIT_USAGE=2
EXIT_UNREACHABLE=3
CONF="${MIKROTIK_CONF:-/etc/agri/mikrotik.conf}"
SSH_TIMEOUT_S="${MIKROTIK_TIMEOUT_S:-15}"

usage() {
  cat >&2 <<'USAGE'
usage: ap-mikrotik.sh <ready|stations|leases|txpower-get|txpower-default|txpower-set DBM> [--dry-run]
exit codes: 0 done, 1 RouterOS refused the command, 2 invalid arguments or configuration, 3 the MikroTik is unreachable
USAGE
}

COMMAND=""
DBM=""
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit "$EXIT_USAGE" ;;
    *)
      if [ -z "$COMMAND" ]; then
        COMMAND="$1"
      elif [ "$COMMAND" = txpower-set ] && [ -z "$DBM" ]; then
        DBM="$1"
      else
        usage
        exit "$EXIT_USAGE"
      fi
      shift
      ;;
  esac
done
case "$COMMAND" in
  ready|stations|leases|txpower-get|txpower-default) [ -z "$DBM" ] || { usage; exit "$EXIT_USAGE"; } ;;
  txpower-set) [[ "$DBM" =~ ^([1-9]|1[0-9]|2[0-9]|30)$ ]] || { echo "error: txpower-set needs a whole dBm from 1 to 30" >&2; exit "$EXIT_USAGE"; } ;;
  *) usage; exit "$EXIT_USAGE" ;;
esac

[ -r "$CONF" ] || { echo "error: cannot read $CONF, copy field/mikrotik/mikrotik.conf.example there" >&2; exit "$EXIT_USAGE"; }
HOST="$(env_value "$CONF" MIKROTIK_HOST)"
PORT="$(env_value "$CONF" MIKROTIK_PORT)"
USER_NAME="$(env_value "$CONF" MIKROTIK_USER)"
KEY="$(env_value "$CONF" MIKROTIK_KEY)"
KNOWN_HOSTS="$(env_value "$CONF" MIKROTIK_KNOWN_HOSTS)"
WLAN="$(env_value "$CONF" MIKROTIK_WLAN)"
PORT="${PORT:-22}"
WLAN="${WLAN:-wlan1}"
[[ "$HOST" =~ $RE_IPV4 ]] || { echo "error: MIKROTIK_HOST in $CONF must be an IPv4 address" >&2; exit "$EXIT_USAGE"; }
[[ "$PORT" =~ $RE_PORT ]] || { echo "error: bad MIKROTIK_PORT in $CONF" >&2; exit "$EXIT_USAGE"; }
[[ "$USER_NAME" =~ ^[A-Za-z][A-Za-z0-9_-]{0,31}$ ]] || { echo "error: bad MIKROTIK_USER in $CONF" >&2; exit "$EXIT_USAGE"; }
[[ "$WLAN" =~ ^[A-Za-z0-9_-]{1,15}$ ]] || { echo "error: bad MIKROTIK_WLAN in $CONF" >&2; exit "$EXIT_USAGE"; }
if [ "$DRY_RUN" -eq 0 ]; then
  [ -r "$KEY" ] || { echo "error: cannot read the SSH key MIKROTIK_KEY=$KEY" >&2; exit "$EXIT_USAGE"; }
  [ -r "$KNOWN_HOSTS" ] || { echo "error: cannot read MIKROTIK_KNOWN_HOSTS=$KNOWN_HOSTS, pin the MikroTik host key first" >&2; exit "$EXIT_USAGE"; }
fi

WLAN_FIND="[find name=$WLAN]"
case "$COMMAND" in
  ready) SCRIPT=":put (\"identity=\" . [/system identity get name]); :put (\"wlan_running=\" . [/interface get $WLAN_FIND running]); :put (\"wlan_disabled=\" . [/interface get $WLAN_FIND disabled])" ;;
  stations) SCRIPT="/interface wireless registration-table print terse without-paging where interface=$WLAN" ;;
  leases) SCRIPT="/ip dhcp-server lease print terse without-paging where dynamic=no" ;;
  txpower-get) SCRIPT=":put (\"tx_power_mode=\" . [/interface wireless get $WLAN_FIND tx-power-mode]); :put (\"tx_power=\" . [/interface wireless get $WLAN_FIND tx-power])" ;;
  txpower-default) SCRIPT="/interface wireless set $WLAN_FIND tx-power-mode=default" ;;
  txpower-set) SCRIPT="/interface wireless set $WLAN_FIND tx-power-mode=all-rates-fixed tx-power=$DBM" ;;
esac

if [ "$DRY_RUN" -eq 1 ]; then
  printf 'would run on %s@%s:%s: %s\n' "$USER_NAME" "$HOST" "$PORT" "$SCRIPT"
  exit 0
fi

set +e
OUTPUT="$(timeout -k 2 "$SSH_TIMEOUT_S" ssh -T -p "$PORT" -i "$KEY" \
  -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=1 \
  -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KNOWN_HOSTS" \
  "$USER_NAME@$HOST" "$SCRIPT" 2> >(tr -d '\r' >&2))"
CODE=$?
set -e
OUTPUT="$(printf '%s\n' "$OUTPUT" | tr -d '\r')"
if [ "$CODE" -eq 124 ] || [ "$CODE" -eq 137 ] || [ "$CODE" -eq 255 ]; then
  echo "error: no answer from the MikroTik $HOST:$PORT within $SSH_TIMEOUT_S s, exit $CODE" >&2
  exit "$EXIT_UNREACHABLE"
fi
if [ "$CODE" -ne 0 ] || printf '%s\n' "$OUTPUT" | grep -Eq '^(failure|syntax error|expected |bad command|no such item|input does not match)'; then
  printf '%s\n' "$OUTPUT" >&2
  echo "error: RouterOS refused '$COMMAND', exit $CODE" >&2
  exit 1
fi
printf '%s\n' "$OUTPUT"
