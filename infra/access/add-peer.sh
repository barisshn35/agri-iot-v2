#!/usr/bin/env bash
set -euo pipefail

usage() { echo "usage: add-peer.sh <name> <public-key> <vpn-ip> [--wg-dir DIR] [--no-live] [--dry-run]" >&2; }

WG_DIR=/etc/wireguard
LIVE=1
DRY_RUN=0
POSITIONAL=()
while [ $# -gt 0 ]; do
  case "$1" in
    --wg-dir) WG_DIR="${2:?--wg-dir needs a value}"; shift 2 ;;
    --no-live) LIVE=0; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) POSITIONAL+=("$1"); shift ;;
  esac
done
[ "${#POSITIONAL[@]}" -eq 3 ] || { usage; exit 2; }
NAME="${POSITIONAL[0]}"
KEY="${POSITIONAL[1]}"
ADDRESS="${POSITIONAL[2]}"
[[ "$NAME" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || { echo "error: bad peer name" >&2; exit 2; }
[[ "$KEY" =~ ^[A-Za-z0-9+/]{43}=$ ]] || { echo "error: not a WireGuard public key" >&2; exit 2; }
[[ "$ADDRESS" =~ ^10\.30\.0\.([0-9]{1,3})$ ]] || { echo "error: the VPN address must be in 10.30.0.0/24" >&2; exit 2; }
HOST_PART="${BASH_REMATCH[1]}"
if [ "$HOST_PART" -lt 2 ] || [ "$HOST_PART" -gt 254 ]; then
  echo "error: the host part must be 2 to 254, .1 is the server" >&2
  exit 2
fi
CONFIG="$WG_DIR/wg0.conf"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "would add peer $NAME, $ADDRESS/32, key $KEY to $CONFIG"
  exit 0
fi
[ -f "$CONFIG" ] || { echo "error: $CONFIG not found, run setup-access.sh" >&2; exit 1; }
if grep -qxF "PublicKey = $KEY" "$CONFIG"; then
  echo "peer already present"
  exit 0
fi
if grep -qxF "AllowedIPs = $ADDRESS/32" "$CONFIG"; then
  echo "error: $ADDRESS is already used by another peer" >&2
  exit 1
fi
printf '\n%s\n%s\n%s\n' "[Peer]" "PublicKey = $KEY" "AllowedIPs = $ADDRESS/32" >> "$CONFIG"
if [ "$LIVE" -eq 1 ]; then
  wg set wg0 peer "$KEY" allowed-ips "$ADDRESS/32"
fi
echo "added peer $NAME"
