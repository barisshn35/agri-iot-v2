#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

usage() { echo "usage: gen-ca.sh [--out DIR] [--days N] [--key-type ec|rsa] [--cn NAME] [--dry-run]" >&2; }

out="$BROKER_DIR/ca"
days=3650
key_type=ec
common_name="agri-iot CA"
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) out="${2:?--out needs a value}"; shift 2 ;;
    --days) days="${2:?--days needs a value}"; shift 2 ;;
    --key-type) key_type="${2:?--key-type needs a value}"; shift 2 ;;
    --cn) common_name="${2:?--cn needs a value}"; shift 2 ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown argument $1" >&2; usage; exit 2 ;;
  esac
done
[[ "$days" =~ ^[1-9][0-9]*$ ]] || { echo "error: --days must be a positive integer" >&2; exit 2; }
case "$key_type" in
  ec|rsa) ;;
  *) echo "error: --key-type must be ec or rsa" >&2; exit 2 ;;
esac
if [ -e "$out/ca.key" ] || [ -e "$out/ca.crt" ]; then
  echo "error: $out already holds a CA; renewing it means reflashing every ESP32, move it away first" >&2
  exit 1
fi
if [ "$dry_run" -eq 1 ]; then
  echo "would create $out/ca.key (private, 0600) and $out/ca.crt (public), $key_type, $days days, CN=$common_name"
  exit 0
fi
mkdir -p "$out"
case "$key_type" in
  ec) openssl ecparam -name prime256v1 -genkey -noout -out "$out/ca.key" ;;
  rsa) openssl genrsa -out "$out/ca.key" 3072 2>/dev/null ;;
esac
chmod 600 "$out/ca.key"
openssl req -x509 -new -sha256 -key "$out/ca.key" -days "$days" -subj "/O=agri-iot/CN=$common_name" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "subjectKeyIdentifier=hash" \
  -out "$out/ca.crt"
chmod 644 "$out/ca.crt"
openssl x509 -in "$out/ca.crt" -noout -subject -enddate
echo "CA: $out/ca.crt (public), $out/ca.key (private, keep it off the VMs)"
