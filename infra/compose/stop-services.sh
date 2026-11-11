#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TABLE="$HERE/placement.tsv"

usage() { echo "usage: stop-services.sh [--vm edge|fog|cloud|hub] [--dry-run]" >&2; }

VM_ARG=""
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --vm) VM_ARG="${2:?--vm needs a value}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown argument $1" >&2; usage; exit 2 ;;
  esac
done

SOURCE="${VM_ARG:-${AGRI_VM:-$(hostname -s 2>/dev/null || hostname)}}"
case "$SOURCE" in
  edge|edge[0-9]*) VM=edge ;;
  fog|cloud|hub) VM="$SOURCE" ;;
  *) echo "error: cannot tell the VM role from '$SOURCE', use --vm edge|fog|cloud|hub" >&2; exit 2 ;;
esac
[ -f "$TABLE" ] || { echo "error: $TABLE not found" >&2; exit 2; }

SERVICES=""
while IFS=$'\t' read -r placement vm services; do
  [ -n "$placement" ] && [ "$vm" = "$VM" ] || continue
  for service in $services; do
    [ "$service" != mosquitto ] || continue
    case " $SERVICES " in
      *" $service "*) ;;
      *) SERVICES="$SERVICES $service" ;;
    esac
  done
done < "$TABLE"
[ -n "$SERVICES" ] || { echo "$VM: no placement services"; exit 0; }

PROFILES="$(echo $SERVICES | tr ' ' ',')"
echo "$VM: stop$SERVICES; infrastructure untouched"
if [ "$DRY_RUN" -eq 1 ]; then
  AGRI_PROFILES="$PROFILES" bash "$HERE/compose.sh" --vm "$VM" --dry-run stop $SERVICES 2>/dev/null | sed 's/^/  would run: /'
else
  AGRI_PROFILES="$PROFILES" bash "$HERE/compose.sh" --vm "$VM" stop $SERVICES
fi
