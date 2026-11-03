#!/usr/bin/env bash
set -o errexit -o nounset -o pipefail

ROUTER_DIR=$(cd "$(dirname "$(readlink -f "$0")")" && pwd -P)
VALIDATE=$ROUTER_DIR/lib/validate.py
DRY_RUN=0
CLEANUP=()

ARGS=()
for arg in "$@"; do
  case $arg in
    --dry-run) DRY_RUN=1 ;;
    *) ARGS+=("$arg") ;;
  esac
done

PLAN=$(python3 "$VALIDATE" plan ${ARGS[@]+"${ARGS[@]}"})
case " ${ARGS[*]-} " in
  *" -h "*|*" --help "*) printf '%s\n' "$PLAN"; exit 0 ;;
esac

run_cleanup() {
  trap - EXIT INT TERM HUP
  if (( ${#CLEANUP[@]} > 0 )); then
    "${CLEANUP[@]}" || printf 'validate-profiles.sh: cannot reset the router profile\n' >&2
  fi
  CLEANUP=()
}

run_step() {
  local kind=$1 output=$2
  shift 2
  if [[ $DRY_RUN == 1 ]]; then
    if [[ $output == - ]]; then printf '%s\n' "$*"; else printf '%s > %s\n' "$*" "$OUT_DIR/$output"; fi
    return 0
  fi
  case $kind in
    switch)
      "$@" || { printf 'validate-profiles.sh: profile switch failed: %s\n' "$*" >&2; exit 1; } ;;
    settle)
      "$@" ;;
    *)
      "$@" > "$OUT_DIR/$output" || printf 'validate-profiles.sh: %s exited with %s\n' "$1" "$?" >&2 ;;
  esac
}

OUT_DIR=""
STEPS=()
while IFS= read -r line; do
  case $line in
    out$'\t'*) OUT_DIR=${line#*$'\t'} ;;
    cleanup$'\t'*) IFS=$'\t' read -r -a CLEANUP <<<"${line#*$'\t'}" ;;
    step$'\t'*) STEPS+=("${line#*$'\t'}") ;;
  esac
done <<<"$PLAN"

if [[ $DRY_RUN == 1 ]]; then
  for step in ${STEPS[@]+"${STEPS[@]}"}; do
    IFS=$'\t' read -r -a fields <<<"$step"
    run_step "${fields[@]}"
  done
  if (( ${#CLEANUP[@]} > 0 )); then printf '%s\n' "${CLEANUP[*]}"; fi
  exit 0
fi

mkdir -p "$OUT_DIR"
trap run_cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
for step in ${STEPS[@]+"${STEPS[@]}"}; do
  IFS=$'\t' read -r -a fields <<<"$step"
  run_step "${fields[@]}"
done
run_cleanup
python3 "$VALIDATE" evaluate ${ARGS[@]+"${ARGS[@]}"} --out "$OUT_DIR"
