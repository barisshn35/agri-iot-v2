#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "usage: gen-cert.sh [--dry-run] <common-name> [ip-address]" >&2
  exit 2
}

dry_run=0
if [ "${1:-}" = "--dry-run" ]; then
  dry_run=1
  shift
fi
case "${1:-}" in
  ""|-*) usage ;;
esac
cn="$1"
ip="${2:-}"
[ "$#" -le 2 ] || usage
if ! [[ "$cn" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$ ]]; then
  echo "invalid common name: $cn" >&2
  exit 2
fi
if [ -n "$ip" ] && ! [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
  echo "invalid IPv4 address: $ip" >&2
  exit 2
fi

dir="$(cd "$(dirname "$0")" && pwd)/certs"
san="DNS:${cn}"
if [ -n "$ip" ]; then
  san="${san},IP:${ip}"
fi

command=(openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1
  -days 825 -sha256
  -keyout "$dir/privkey.pem" -out "$dir/fullchain.pem"
  -subj "/CN=${cn}" -addext "subjectAltName=${san}"
  -addext "keyUsage=digitalSignature" -addext "extendedKeyUsage=serverAuth")

if [ "$dry_run" -eq 1 ]; then
  echo "would run: ${command[*]}"
  exit 0
fi

mkdir -p "$dir"
umask 077
"${command[@]}"
chmod 644 "$dir/fullchain.pem"
if chgrp 101 "$dir/privkey.pem" 2>/dev/null; then
  chmod 640 "$dir/privkey.pem"
else
  echo "run: sudo chgrp 101 $dir/privkey.pem && sudo chmod 640 $dir/privkey.pem" >&2
fi
echo "certificate written to $dir (valid 825 days, SAN: $san)"
