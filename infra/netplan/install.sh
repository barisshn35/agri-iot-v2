#!/usr/bin/env bash
set -euo pipefail

usage() { echo "usage: install.sh <netplan.yaml> [--no-apply] [--dry-run]" >&2; }

source_file=""
apply=1
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --no-apply) apply=0; shift ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) [ -z "$source_file" ] || { usage; exit 2; }; source_file="$1"; shift ;;
  esac
done
[ -n "$source_file" ] || { usage; exit 2; }
[ -f "$source_file" ] || { echo "error: $source_file not found" >&2; exit 2; }
target=/etc/netplan/60-agri-iot.yaml
cloud_init=/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
if [ "$dry_run" -eq 1 ]; then
  echo "would disable cloud-init network rendering, park other files in /etc/netplan and install $source_file as $target"
  [ "$apply" -eq 0 ] || echo "would run netplan apply"
  exit 0
fi
[ "$EUID" -eq 0 ] || { echo "error: run as root" >&2; exit 1; }
if [ -d /etc/cloud/cloud.cfg.d ] && [ ! -f "$cloud_init" ]; then
  echo "network: {config: disabled}" > "$cloud_init"
fi
for existing in /etc/netplan/*.yaml; do
  if [ -e "$existing" ] && [ "$existing" != "$target" ]; then
    mv "$existing" "$existing.agri-bak"
    echo "parked $existing"
  fi
done
if [ -f "$target" ] && cmp -s "$source_file" "$target"; then
  echo "unchanged: $target"
else
  install -m 0600 "$source_file" "$target"
  echo "installed: $target"
fi
netplan generate
if [ "$apply" -eq 1 ]; then
  netplan apply
  ip -br addr
  ip route
fi
