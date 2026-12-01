#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

usage() {
  cat >&2 <<'USAGE'
usage: switch-mode.sh <edge|fog|cloud> [--tls on|off] [--hub-profile full|constrained] [--metrics] [--reset-state] [--no-up] [--wait] [--set KEY=VALUE]... [--dry-run]
USAGE
}

MODE=""
TLS=off
HUB_PROFILE=""
DRY_RUN=0
FORWARD=()
while [ $# -gt 0 ]; do
  case "$1" in
    --tls) TLS="${2:?--tls needs a value}"; shift 2 ;;
    --hub-profile) HUB_PROFILE="${2:?--hub-profile needs a value}"; shift 2 ;;
    --metrics|--reset-state|--no-up|--wait) FORWARD+=("$1"); shift ;;
    --set)
      case "${2:-}" in
        DEVICE_FILTER=*) echo "error: the field mode fixes DEVICE_FILTER=n1" >&2; exit 2 ;;
      esac
      FORWARD+=(--set "${2:?--set needs KEY=VALUE}")
      shift 2
      ;;
    --dry-run) DRY_RUN=1; FORWARD+=(--dry-run); shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) [ -z "$MODE" ] || { usage; exit 2; }; MODE="$1"; shift ;;
  esac
done
case "$MODE" in
  edge|fog|cloud) ;;
  *) echo "error: mode must be edge, fog or cloud" >&2; usage; exit 2 ;;
esac
case "$TLS" in
  on|off) ;;
  *) echo "error: --tls must be on or off" >&2; exit 2 ;;
esac
case "$HUB_PROFILE" in
  ""|full|constrained) ;;
  *) echo "error: --hub-profile must be full or constrained" >&2; exit 2 ;;
esac
PROFILE_FILE="$COMPOSE_DIR/hub/profile.env"
if [ -n "$HUB_PROFILE" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "would write HUB_PROFILE=$HUB_PROFILE to $PROFILE_FILE"
  else
    printf 'HUB_PROFILE=%s\n' "$HUB_PROFILE" > "$PROFILE_FILE.tmp"
    mv "$PROFILE_FILE.tmp" "$PROFILE_FILE"
  fi
  if [ "$HUB_PROFILE" = constrained ]; then
    echo "hub profile constrained: mosquitto, gateway, decision and nodewatch get cpus 0.5 and 512m (infra/compose/hub/docker-compose.constrained.yml)"
  else
    echo "hub profile full: no extra limits"
  fi
fi
if [ "$MODE" = cloud ] && [ "$DRY_RUN" -eq 0 ] && [ -z "$(env_value "$HUB_ENV_FILE" UPSTREAM_MQTT_HOST)" ]; then
  echo "error: cloud mode needs UPSTREAM_MQTT_HOST in $HUB_ENV_FILE" >&2
  exit 2
fi

PREVIOUS="$(env_value "$COMPOSE_DIR/hub/placement.env" PLACEMENT)"
bash "$COMPOSE_DIR/switch-placement.sh" "$MODE" --vm hub --net-profile clear --set DEVICE_FILTER=n1 "${FORWARD[@]+"${FORWARD[@]}"}"

if [ -n "$PREVIOUS" ] && [ "$PREVIOUS" = "$MODE" ]; then
  echo "firmware: MODE is unchanged, no reflash for the mode"
else
  echo "firmware: MODE is a build flag, so this change is not finished until both nodes are reflashed:"
fi
echo "  cd firmware"
echo "  AGRI_MODE=$MODE pio run -e field-tls-$TLS -t upload --upload-port <N1 port>"
echo "  AGRI_MODE=$MODE pio run -e climate-tls-$TLS -t upload --upload-port <N2 port>"
