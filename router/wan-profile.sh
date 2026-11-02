#!/usr/bin/env bash
source "$(dirname "$(readlink -f "$0")")/lib/common.sh"

usage() {
  cat <<TEXT
Usage: $PROG [--dry-run] [--config FILE] [--profiles FILE] good|rural|poor|bad|clear

Applies the profile from profiles.conf to the egress of wan-a and wan-b.
Exit codes: 0 applied, 1 runtime failure, 2 invalid arguments, 3 outage active.
TEXT
}

main() {
  local action=""
  while (( $# > 0 )); do
    case $1 in
      --dry-run) DRY_RUN=1 ;;
      --config) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; ROUTER_CONF=$2; shift ;;
      --profiles) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; PROFILES_CONF=$2; shift ;;
      -h|--help) usage; exit 0 ;;
      -*) usage >&2; exit "$EXIT_USAGE" ;;
      *) [[ -z $action ]] || { usage >&2; exit "$EXIT_USAGE"; }; action=$1 ;;
    esac
    shift
  done
  [[ -n $action ]] || { usage >&2; exit "$EXIT_USAGE"; }

  load_profiles
  resolve_profile "$action" || { usage >&2; die "unknown profile $(printf '%q' "$action")"; }
  local wanted=$PROFILE
  load_config
  require_root
  resolve_wan_ifaces
  check_outage_marker

  local iface
  for iface in "$WAN_A_IF" "$WAN_B_IF"; do
    apply_profile "$iface" "$wanted" || die "cannot apply $wanted to $iface" "$EXIT_RUNTIME"
  done
  save_profile "$wanted"
  log "profile $wanted applied to $WAN_A_IF and $WAN_B_IF"
  for iface in "$WAN_A_IF" "$WAN_B_IF"; do
    run_ok tc qdisc show dev "$iface"
  done
}

main "$@"
