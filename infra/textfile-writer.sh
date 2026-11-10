#!/usr/bin/env bash
set -euo pipefail

TEXTFILE_DIR=/var/lib/node_exporter/textfile_collector
WRITER="${SUDO_USER:-}"
GROUP=""
DRY_RUN=0

usage() {
  cat >&2 <<'USAGE'
usage: textfile-writer.sh [--user NAME] [--group NAME] [--dry-run]
  Monitoring VM: lets NAME (default: the sudo user) write the node_exporter textfile folder.
  The folder becomes root:GROUP mode 2775; GROUP defaults to the primary group of NAME.
USAGE
}

need_value() { [ $# -ge 2 ] && [ -n "$2" ] || { echo "error: $1 needs a value" >&2; exit 2; }; }

while [ $# -gt 0 ]; do
  case "$1" in
    --user) need_value "$@"; WRITER="$2"; shift 2 ;;
    --group) need_value "$@"; GROUP="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done

NAME_RE='^[a-z_][a-z0-9_-]{0,31}$'
[[ "$WRITER" =~ $NAME_RE ]] || { echo "error: --user is required (or run with sudo), a user name" >&2; exit 2; }
[ -z "$GROUP" ] || [[ "$GROUP" =~ $NAME_RE ]] || { echo "error: bad --group" >&2; exit 2; }
[ "$WRITER" != root ] || { echo "error: --user must not be root" >&2; exit 2; }

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '    [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

if [ "$DRY_RUN" -eq 0 ]; then
  [ "$EUID" -eq 0 ] || { echo "error: run as root or use --dry-run" >&2; exit 1; }
  id "$WRITER" >/dev/null 2>&1 || { echo "error: user $WRITER does not exist" >&2; exit 1; }
  id node_exporter >/dev/null 2>&1 || { echo "error: user node_exporter missing, run template/prepare.sh first" >&2; exit 1; }
fi
if [ -z "$GROUP" ]; then
  GROUP="$(id -gn "$WRITER" 2>/dev/null || true)"
  [ -n "$GROUP" ] || GROUP="$WRITER"
fi
[ "$GROUP" != node_exporter ] || { echo "error: --group must not be node_exporter" >&2; exit 2; }

if [ "$DRY_RUN" -eq 0 ] && ! getent group "$GROUP" >/dev/null 2>&1; then
  echo "error: group $GROUP does not exist" >&2
  exit 1
fi
if [ "$DRY_RUN" -eq 0 ] && id -nG "$WRITER" | tr ' ' '\n' | grep -qx "$GROUP"; then
  printf '    %s already in group %s\n' "$WRITER" "$GROUP"
else
  run usermod -aG "$GROUP" "$WRITER"
fi
run install -d "$TEXTFILE_DIR"
run chown "root:$GROUP" "$TEXTFILE_DIR"
run chmod 2775 "$TEXTFILE_DIR"
printf '    %s: root:%s 2775, writable by %s, readable by node_exporter\n' "$TEXTFILE_DIR" "$GROUP" "$WRITER"
