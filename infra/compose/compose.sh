#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() { echo "usage: compose.sh [--vm edge|fog|cloud|hub] [--dry-run] <docker compose arguments>" >&2; }

VM_ARG=""
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --vm) VM_ARG="${2:?--vm needs a value}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) break ;;
  esac
done
[ $# -gt 0 ] || { usage; exit 2; }

SOURCE="${VM_ARG:-${AGRI_VM:-$(hostname -s 2>/dev/null || hostname)}}"
case "$SOURCE" in
  edge|edge[0-9]*) VM=edge ;;
  fog|cloud|hub) VM="$SOURCE" ;;
  *) echo "error: cannot tell the VM role from '$SOURCE', use --vm edge|fog|cloud|hub" >&2; exit 2 ;;
esac

DIRECTORY="$HERE/$VM"
ARGUMENTS=(-f "$DIRECTORY/docker-compose.yml" --project-directory "$DIRECTORY")
EDGE_ENV="${AGRI_EDGE_ENV:-/etc/agri-iot/edge.env}"
if [ "$VM" = edge ] && [ -f "$EDGE_ENV" ]; then
  ARGUMENTS+=(--env-file "$EDGE_ENV")
elif [ "$VM" = edge ]; then
  echo "warning: $EDGE_ENV not found, run infra/edge-new.sh <k> --apply" >&2
fi
if [ -f "$DIRECTORY/.env" ]; then
  ARGUMENTS+=(--env-file "$DIRECTORY/.env")
  if [ "$VM" = edge ]; then
    IDENTITY_IN_ENV="$(sed -n -E 's/^[[:space:]]*(export[[:space:]]+)?(EDGE_ID|NODE_ID|MQTT_HOST|MQTT_PORT|FIELD_IP|MGMT_IP)[[:space:]]*=.*/\2/p' "$DIRECTORY/.env" | sort -u | tr '\n' ' ')"
    if [ -n "$IDENTITY_IN_ENV" ]; then
      echo "warning: $DIRECTORY/.env sets ${IDENTITY_IN_ENV% }; it is read after $EDGE_ENV and overrides the identity of this VM, remove these lines" >&2
    fi
  fi
else
  echo "warning: $DIRECTORY/.env not found, copy .env.example" >&2
fi
if [ -f "$DIRECTORY/placement.env" ]; then
  ARGUMENTS+=(--env-file "$DIRECTORY/placement.env")
fi
if [ "$VM" = hub ] && [ -f "$DIRECTORY/profile.env" ] && grep -qx 'HUB_PROFILE=constrained' "$DIRECTORY/profile.env"; then
  ARGUMENTS+=(-f "$DIRECTORY/docker-compose.constrained.yml")
fi

PROFILES=""
if [ "${AGRI_ALL_PROFILES:-0}" = "1" ]; then
  PROFILES="$(sed -n -E 's/^[[:space:]]+profiles:[[:space:]]*\[([^]]*)\].*/\1/p' "$DIRECTORY/docker-compose.yml" | tr ',' '\n' | tr -d " \"'" | sed '/^$/d' | sort -u | paste -sd, -)"
else
  if [ -f "$DIRECTORY/placement.env" ]; then
    PROFILES="$(sed -n 's/^AGRI_COMPOSE_PROFILES=//p' "$DIRECTORY/placement.env" | tail -n 1)"
  fi
  if [ -n "${AGRI_PROFILES:-}" ]; then
    PROFILES="${PROFILES:+$PROFILES,}$AGRI_PROFILES"
  fi
fi
if [ -n "$PROFILES" ]; then
  IFS=',' read -r -a PROFILE_LIST <<< "$PROFILES"
  for profile in "${PROFILE_LIST[@]}"; do
    ARGUMENTS+=(--profile "$profile")
  done
fi

unset COMPOSE_PROFILES
if [ "$DRY_RUN" -eq 1 ]; then
  printf 'docker compose'
  printf ' %s' "${ARGUMENTS[@]}" "$@"
  printf '\n'
  exit 0
fi
exec docker compose "${ARGUMENTS[@]}" "$@"
