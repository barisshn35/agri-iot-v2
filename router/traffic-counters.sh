#!/usr/bin/env bash
source "$(dirname "$(readlink -f "$0")")/lib/common.sh"

PROM_NAME=agri_router.prom

usage() {
  cat <<TEXT
Usage: $PROG [--dry-run] [--config FILE] load|export|show

  load    create table inet agri_acct, counters start at 0
  export  write the counters to TEXTFILE_DIR/$PROM_NAME
  show    print the same text to stdout
Exit codes: 0 done, 1 counters unreadable or not root, 2 invalid arguments.
TEXT
}

render_metrics() {
  awk '
    $1 == "counter" && $2 ~ /^(rx|tx)_wan_[ab]$/ && $3 == "{" { name = $2; next }
    name != "" && $1 == "packets" && $3 == "bytes" { bytes[name] = $4; name = ""; next }
    END {
      if (!(("tx_wan_a" in bytes) && ("tx_wan_b" in bytes) && ("rx_wan_a" in bytes) && ("rx_wan_b" in bytes))) exit 1
      print "# HELP agri_wan_tx_bytes_total IP bytes sent on a WAN link, counted before netem."
      print "# TYPE agri_wan_tx_bytes_total counter"
      print "agri_wan_tx_bytes_total{iface=\"wan-a\"} " bytes["tx_wan_a"]
      print "agri_wan_tx_bytes_total{iface=\"wan-b\"} " bytes["tx_wan_b"]
      print "# HELP agri_wan_rx_bytes_total IP bytes received on a WAN link."
      print "# TYPE agri_wan_rx_bytes_total counter"
      print "agri_wan_rx_bytes_total{iface=\"wan-a\"} " bytes["rx_wan_a"]
      print "agri_wan_rx_bytes_total{iface=\"wan-b\"} " bytes["rx_wan_b"]
    }'
}

profile_metric() {
  saved_profile
  printf '# HELP agri_router_profile_info Netem profile saved by wan-profile.sh; the active one has the value 1.\n'
  printf '# TYPE agri_router_profile_info gauge\n'
  printf 'agri_router_profile_info{profile="%s"} 1\n' "$PROFILE"
}

read_metrics() {
  local counters
  counters=$(nft list table inet agri_acct 2>/dev/null | render_metrics) || return 1
  printf '%s\n' "$counters"
  profile_metric
}

export_metrics() {
  local path=$TEXTFILE_DIR/$PROM_NAME text
  if [[ $DRY_RUN == 1 ]]; then
    format_command nft list table inet agri_acct
    format_command mv "$path.tmp" "$path"
    return 0
  fi
  if ! text=$(read_metrics); then
    rm -f "$path"
    die "cannot read table inet agri_acct" "$EXIT_RUNTIME"
  fi
  printf '%s\n' "$text" | write_file "$path" 0644
}

show_metrics() {
  if [[ $DRY_RUN == 1 ]]; then
    format_command nft list table inet agri_acct
    return 0
  fi
  read_metrics || die "cannot read table inet agri_acct" "$EXIT_RUNTIME"
}

main() {
  local action=""
  while (( $# > 0 )); do
    case $1 in
      --dry-run) DRY_RUN=1 ;;
      --config) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; ROUTER_CONF=$2; shift ;;
      -h|--help) usage; exit 0 ;;
      load|export|show) [[ -z $action ]] || { usage >&2; exit "$EXIT_USAGE"; }; action=$1 ;;
      *) usage >&2; exit "$EXIT_USAGE" ;;
    esac
    shift
  done
  [[ -n $action ]] || { usage >&2; exit "$EXIT_USAGE"; }
  load_config
  load_profiles
  require_root
  case $action in
    load)
      resolve_wan_ifaces
      nft_apply "$(acct_ruleset)" ;;
    export) export_metrics ;;
    show) show_metrics ;;
  esac
}

main "$@"
