#!/usr/bin/env bash
set -euo pipefail

SYSFS="${CPU_GOVERNOR_SYSFS:-/sys}"

usage() { echo "usage: cpu-governor.sh <get|set GOVERNOR> [--dry-run]" >&2; }

COMMAND="${1:-}"
WANTED="${2:-}"
DRY_RUN=0
for argument in "$@"; do
  [ "$argument" != --dry-run ] || DRY_RUN=1
done
case "$COMMAND" in
  get) ;;
  set) [[ "$WANTED" =~ ^(performance|powersave|schedutil|ondemand|conservative|userspace)$ ]] || { usage; exit 2; } ;;
  *) usage; exit 2 ;;
esac

FILES=()
for file in "$SYSFS"/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor; do
  [ -e "$file" ] && FILES+=("$file")
done
if [ "${#FILES[@]}" -eq 0 ]; then
  echo "previous= applied= reason=no cpufreq scaling_governor on this machine"
  exit 0
fi
PREVIOUS="$(cat "${FILES[@]}" | sort | uniq -c | sort -rn | awk 'NR==1 {print $2}')"
if [ "$COMMAND" = get ]; then
  echo "previous=$PREVIOUS applied=$PREVIOUS"
  exit 0
fi
AVAILABLE="$(cat "$(dirname "${FILES[0]}")/scaling_available_governors" 2>/dev/null || true)"
if [ -n "$AVAILABLE" ] && [[ " $AVAILABLE " != *" $WANTED "* ]]; then
  echo "previous=$PREVIOUS applied=$PREVIOUS reason=$WANTED not in: $AVAILABLE"
  exit 0
fi
if [ "$DRY_RUN" -eq 1 ]; then
  echo "would write $WANTED to ${#FILES[@]} scaling_governor files"
  exit 0
fi
[ "$(id -u)" -eq 0 ] || { echo "error: run as root" >&2; exit 1; }
for file in "${FILES[@]}"; do
  printf '%s\n' "$WANTED" > "$file"
done
APPLIED="$(cat "${FILES[@]}" | sort -u | tr '\n' ' ' | sed 's/ $//')"
echo "previous=$PREVIOUS applied=$APPLIED"
