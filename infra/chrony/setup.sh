#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() { echo "usage: setup.sh client --server IP | server --allow CIDR [--allow CIDR] [--upstream pool|none|LINE] [--initial-step] [--dry-run]" >&2; }

mode="${1:-}"
[ $# -eq 0 ] || shift
server=""
allow=""
allows=()
POOL_LINE="pool ntp.ubuntu.com iburst maxsources 4"
upstream=pool
initial_step=0
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --server) server="${2:?--server needs a value}"; shift 2 ;;
    --allow) allows+=("${2:?--allow needs a value}"); allow="${allow:-$2}"; shift 2 ;;
    --upstream) upstream="${2:?--upstream needs a value}"; shift 2 ;;
    --initial-step) initial_step=1; shift ;;
    --dry-run) dry_run=1; shift ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done
valid() { [[ "$1" =~ ^[0-9A-Za-z.:/_-]+$ ]]; }
case "$mode" in
  client) valid "$server" || { echo "error: --server IP is required" >&2; exit 2; } ;;
  server)
    valid "$allow" || { echo "error: --allow CIDR is required" >&2; exit 2; }
    for cidr in "${allows[@]}"; do valid "$cidr" || { echo "error: bad --allow $cidr" >&2; exit 2; }; done
    [[ "$upstream" =~ ^[0-9A-Za-z.:/_\ -]+$ ]] || { echo "error: bad --upstream" >&2; exit 2; }
    if [ "$initial_step" -eq 1 ] && [ "$upstream" != none ]; then
      echo "error: --initial-step needs --upstream none" >&2; exit 2
    fi
    ;;
  *) usage; exit 2 ;;
esac
work="$(mktemp)"
trap 'rm -f "$work"' EXIT
if [ "$mode" = client ]; then
  sed "s|@NTP_SERVER@|$server|" "$HERE/client.conf.tmpl" > "$work"
else
  allow_lines="${allows[0]}"
  for cidr in "${allows[@]:1}"; do allow_lines="$allow_lines\nallow $cidr"; done
  case "$upstream" in
    none) source_line=""; local_line="local stratum 8" ;;
    pool) source_line="$POOL_LINE"; local_line="local stratum 10 orphan" ;;
    *) source_line="$upstream"; local_line="local stratum 10 orphan" ;;
  esac
  if [ -n "$source_line" ]; then
    sed -e "s|@ALLOW_CIDR@|$allow_lines|" -e "s|@UPSTREAM@|$source_line|" -e "s|@LOCAL@|$local_line|" "$HERE/server.conf.tmpl" > "$work"
  else
    sed -e "s|@ALLOW_CIDR@|$allow_lines|" -e "/@UPSTREAM@/d" -e "s|@LOCAL@|$local_line|" "$HERE/server.conf.tmpl" > "$work"
  fi
fi
target=/etc/chrony/chrony.conf
run() {
  if [ "$dry_run" -eq 1 ]; then
    echo "[dry-run] $*"
  else
    "$@"
  fi
}
LOG_DIR=/var/log/chrony
open_log_dir() {
  local dir="$1"
  if [ ! -d "$dir" ]; then
    if id _chrony >/dev/null 2>&1; then
      install -d -m 0755 -o _chrony -g _chrony "$dir"
    else
      install -d -m 0755 "$dir"
    fi
    echo "$dir created with mode 0755"
  elif [ "$(stat -c %a "$dir")" != 755 ]; then
    chmod 0755 "$dir"
    echo "$dir mode set to 0755, the orchestrator user can read tracking.log"
  else
    echo "$dir mode 0755 unchanged"
  fi
}
timesyncd_present() {
  command -v systemctl >/dev/null 2>&1 && [ -n "$(systemctl list-unit-files --no-legend systemd-timesyncd.service 2>/dev/null)" ]
}
echo "chrony $mode config: $target"
if [ "$dry_run" -eq 1 ]; then
  sed 's/^/  | /' "$work"
else
  [ "$EUID" -eq 0 ] || { echo "error: run as root" >&2; exit 1; }
fi
if command -v vmware-toolbox-cmd >/dev/null 2>&1 && [ "$(vmware-toolbox-cmd timesync status 2>/dev/null)" = "Enabled" ]; then
  if [ "$dry_run" -eq 1 ]; then
    echo "[dry-run] vmware-toolbox-cmd timesync disable"
  else
    vmware-toolbox-cmd timesync disable >/dev/null
    echo "VMware Tools timesync disabled"
  fi
fi
if [ "$dry_run" -eq 1 ]; then
  echo "[dry-run] if systemd-timesyncd.service exists: systemctl disable --now systemd-timesyncd"
elif timesyncd_present; then
  systemctl disable --now systemd-timesyncd >/dev/null 2>&1 || true
  echo "systemd-timesyncd disabled"
fi
if [ -f "$target" ] && cmp -s "$work" "$target"; then
  echo "unchanged"
else
  if [ -f "$target" ] && [ ! -f "$target.orig" ]; then
    run cp -p "$target" "$target.orig"
  fi
  run install -m 0644 "$work" "$target"
  run systemctl restart chrony
fi
if [ "$initial_step" -eq 1 ]; then
  echo "one-time clock step from $POOL_LINE"
  if ! run chronyd -q -t 30 "pidfile /run/chrony/initial-step.pid" "port 0" "cmdport 0" "bindcmdaddress /" "$POOL_LINE"; then
    echo "error: the one-time step failed, the local reference is installed but the clock was not stepped" >&2
    exit 1
  fi
fi
if [ "$dry_run" -eq 1 ]; then
  echo "[dry-run] chmod 0755 $LOG_DIR (only when its mode is not 0755)"
else
  open_log_dir "$LOG_DIR"
fi
run systemctl enable --now chrony
if [ "$dry_run" -eq 1 ]; then
  echo "dry-run: not installed"
else
  echo "chrony enabled and running"
fi
