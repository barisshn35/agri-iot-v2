#!/usr/bin/env bash
source "$(dirname "$(readlink -f "$0")")/lib/common.sh"

usage() {
  cat <<TEXT
Usage: $PROG [--dry-run] [--config FILE] [--profiles FILE]

Boot state: links up, profile clear, offloads off, guard and counters loaded.
Exit codes: 0 done, 1 runtime failure, 2 invalid arguments.
TEXT
}

main() {
  while (( $# > 0 )); do
    case $1 in
      --dry-run) DRY_RUN=1 ;;
      --config) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; ROUTER_CONF=$2; shift ;;
      --profiles) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; PROFILES_CONF=$2; shift ;;
      -h|--help) usage; exit 0 ;;
      *) usage >&2; exit "$EXIT_USAGE" ;;
    esac
    shift
  done
  load_config
  load_profiles
  require_root
  resolve_wan_ifaces

  local iface
  for iface in "$WAN_A_IF" "$WAN_B_IF"; do
    run_ok ip link set dev "$iface" up
    apply_profile "$iface" clear || die "cannot clear $iface" "$EXIT_RUNTIME"
  done
  save_profile clear
  run_quiet rm -f "$STATE_DIR/outage"
  offloads_off
  nft_apply "$(guard_ruleset)"
  allow_wan_forwarding
  nft_apply "$(acct_ruleset)"
  log "router ready: profile clear, guard and counters loaded"
}

main "$@"
