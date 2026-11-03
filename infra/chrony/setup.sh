#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() { echo "usage: setup.sh client --server IP | server --allow CIDR [--allow CIDR] [--upstream LINE] [--dry-run]" >&2; }

mode="${1:-}"
[ $# -eq 0 ] || shift
server=""
allow=""
allows=()
upstream="pool ntp.ubuntu.com iburst maxsources 4"
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --server) server="${2:?--server needs a value}"; shift 2 ;;
    --allow) allows+=("${2:?--allow needs a value}"); allow="${allow:-$2}"; shift 2 ;;
    --upstream) upstream="${2:?--upstream needs a value}"; shift 2 ;;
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
  sed -e "s|@ALLOW_CIDR@|$allow_lines|" -e "s|@UPSTREAM@|$upstream|" "$HERE/server.conf.tmpl" > "$work"
fi
target=/etc/chrony/chrony.conf
echo "chrony $mode config: $target"
if [ "$dry_run" -eq 1 ]; then
  sed 's/^/  | /' "$work"
  echo "dry-run: not installed"
  exit 0
fi
[ "$EUID" -eq 0 ] || { echo "error: run as root" >&2; exit 1; }
if command -v vmware-toolbox-cmd >/dev/null 2>&1 && [ "$(vmware-toolbox-cmd timesync status 2>/dev/null)" = "Enabled" ]; then
  vmware-toolbox-cmd timesync disable >/dev/null
  echo "VMware Tools timesync disabled"
fi
if [ -f "$target" ] && cmp -s "$work" "$target"; then
  echo "unchanged"
else
  if [ -f "$target" ] && [ ! -f "$target.orig" ]; then
    cp -p "$target" "$target.orig"
  fi
  install -m 0644 "$work" "$target"
  systemctl restart chrony
  echo "installed, chrony restarted"
fi
systemctl enable chrony >/dev/null 2>&1 || true
timedatectl set-ntp false >/dev/null 2>&1 || true
