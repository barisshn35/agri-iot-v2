#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

usage() { echo "usage: gen-server-cert.sh <cloud|hub> [--san NAME]... [--ca-dir DIR] [--out-dir DIR] [--days N] [--key-type ec|rsa] [--dry-run]" >&2; }

[ $# -ge 1 ] || { usage; exit 2; }
case "$1" in
  -h|--help) usage; exit 0 ;;
  cloud) names=(10.10.3.1 10.20.0.11 mosquitto 127.0.0.1 localhost) ;;
  hub) names=(192.168.50.1 mosquitto 127.0.0.1 localhost) ;;
  *) echo "error: tier must be cloud or hub, fog has no TLS listener" >&2; usage; exit 2 ;;
esac
tier="$1"
shift
ca_dir="$BROKER_DIR/ca"
out="$BROKER_DIR/$tier/secrets/certs"
days=825
key_type=ec
dry_run=0
public_given=0
while [ $# -gt 0 ]; do
  case "$1" in
    --san) names+=("${2:?--san needs a value}"); public_given=1; shift 2 ;;
    --ca-dir) ca_dir="${2:?--ca-dir needs a value}"; shift 2 ;;
    --out-dir) out="${2:?--out-dir needs a value}"; shift 2 ;;
    --days) days="${2:?--days needs a value}"; shift 2 ;;
    --key-type) key_type="${2:?--key-type needs a value}"; shift 2 ;;
    --dry-run) dry_run=1; shift ;;
    *) echo "error: unknown argument $1" >&2; usage; exit 2 ;;
  esac
done
[[ "$days" =~ ^[1-9][0-9]*$ ]] || { echo "error: --days must be a positive integer" >&2; exit 2; }
case "$key_type" in
  ec) key_usage="digitalSignature" ;;
  rsa) key_usage="digitalSignature,keyEncipherment" ;;
  *) echo "error: --key-type must be ec or rsa" >&2; exit 2 ;;
esac
san=""
seen=" "
for name in "${names[@]}"; do
  case "$seen" in
    *" $name "*) continue ;;
  esac
  seen="$seen$name "
  if [[ "$name" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || [[ "$name" == *:* ]]; then
    entry="IP:$name"
  elif [[ "$name" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]]; then
    entry="DNS:$name"
  else
    echo "error: not a host name or IP address: $name" >&2
    exit 2
  fi
  san="${san:+$san,}$entry"
done
if [ "$tier" = cloud ] && [ "$public_given" -eq 0 ]; then
  echo "warning: no --san for the public NSX DNAT address, the field hub cannot verify this certificate" >&2
fi
if [ "$dry_run" -eq 1 ]; then
  echo "would issue $out/server.crt and server.key from $ca_dir, $days days, subjectAltName=$san"
  exit 0
fi
[ -f "$ca_dir/ca.key" ] && [ -f "$ca_dir/ca.crt" ] || { echo "error: no CA in $ca_dir, run gen-ca.sh" >&2; exit 1; }
mkdir -p "$out"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
case "$key_type" in
  ec) openssl ecparam -name prime256v1 -genkey -noout -out "$work/server.key" ;;
  rsa) openssl genrsa -out "$work/server.key" 2048 2>/dev/null ;;
esac
openssl req -new -sha256 -key "$work/server.key" -subj "/O=agri-iot/CN=${names[0]}" -out "$work/server.csr"
printf '%s\n' \
  "basicConstraints=critical,CA:FALSE" \
  "keyUsage=critical,$key_usage" \
  "extendedKeyUsage=serverAuth" \
  "subjectAltName=$san" \
  "authorityKeyIdentifier=keyid" \
  "subjectKeyIdentifier=hash" > "$work/ext.cnf"
openssl x509 -req -sha256 -in "$work/server.csr" -CA "$ca_dir/ca.crt" -CAkey "$ca_dir/ca.key" \
  -set_serial "0x$(openssl rand -hex 16)" -days "$days" -extfile "$work/ext.cnf" -out "$work/server.crt" 2>/dev/null
openssl verify -CAfile "$ca_dir/ca.crt" "$work/server.crt" >/dev/null
install -m 640 "$work/server.key" "$out/server.key"
install -m 644 "$work/server.crt" "$out/server.crt"
install -m 644 "$ca_dir/ca.crt" "$out/ca.crt"
openssl x509 -in "$out/server.crt" -noout -subject -enddate -ext subjectAltName
echo "server certificate: $out, restart mosquitto to load it"
