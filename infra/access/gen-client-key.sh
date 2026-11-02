#!/usr/bin/env bash
set -euo pipefail

usage() { echo "usage: gen-client-key.sh <name> [--dir DIR] [--dry-run]" >&2; }

NAME=""
DIRECTORY="$HOME/.config/agri-iot/wg"
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIRECTORY="${2:?--dir needs a value}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) [ -z "$NAME" ] || { usage; exit 2; }; NAME="$1"; shift ;;
  esac
done
[[ "$NAME" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || { echo "error: a client name is required" >&2; usage; exit 2; }
KEY_FILE="$DIRECTORY/$NAME.key"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "would generate $KEY_FILE on this machine and print its public key"
  exit 0
fi
if [ -e "$KEY_FILE" ]; then
  echo "error: $KEY_FILE exists, keeping it" >&2
  exit 1
fi
command -v wg >/dev/null 2>&1 || { echo "error: install wireguard-tools first" >&2; exit 1; }
mkdir -p "$DIRECTORY"
(umask 077 && wg genkey > "$KEY_FILE")
echo "private key, stays here: $KEY_FILE"
echo "public key, give this to the operator of the access VM:"
wg pubkey < "$KEY_FILE"
