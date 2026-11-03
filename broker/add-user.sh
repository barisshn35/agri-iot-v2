#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

usage() { echo "usage: add-user.sh <fog|cloud|hub> <user> <role> [--secrets-dir DIR] [--dry-run] | add-user.sh --roles <fog|cloud|hub>" >&2; }

python_bin="$(find_python)"
if [ "${1:-}" = "--roles" ]; then
  [ $# -eq 2 ] || { usage; exit 2; }
  exec "$python_bin" "$BROKER_DIR/mosq_users.py" roles --tier "$2"
fi
case "${1:-}" in
  -h|--help) usage; exit 0 ;;
esac
dry_run=0
secrets_args=()
positional=()
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) dry_run=1; shift ;;
    --secrets-dir) secrets_args=(--secrets-dir "${2:?--secrets-dir needs a value}"); shift 2 ;;
    -*) echo "error: unknown option $1" >&2; usage; exit 2 ;;
    *) positional+=("$1"); shift ;;
  esac
done
[ "${#positional[@]}" -eq 3 ] || { usage; exit 2; }
tier="${positional[0]}"
user="${positional[1]}"
role="${positional[2]}"
"$python_bin" "$BROKER_DIR/mosq_users.py" check --tier "$tier" --user "$user" --role "$role" >/dev/null
if [ "$dry_run" -eq 1 ]; then
  echo "would add $user with role $role to the $tier passwd and acl"
  exit 0
fi
password="$(read_secret "password for $user")"
printf '%s\n' "$password" | "$python_bin" "$BROKER_DIR/mosq_users.py" add --tier "$tier" --user "$user" --role "$role" "${secrets_args[@]+"${secrets_args[@]}"}"
