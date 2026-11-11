#!/usr/bin/env bash
set -o errexit -o nounset -o pipefail
umask 022
export LC_ALL=C

ROUTER_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
PROG=${0##*/}
DRY_RUN=0

EXIT_RUNTIME=1
EXIT_USAGE=2
EXIT_OUTAGE_ACTIVE=3

_OCT='(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])'
RE_IPV4="^(${_OCT}\\.){3}${_OCT}\$"
RE_CIDR="^(${_OCT}\\.){3}${_OCT}/([0-9]|[12][0-9]|3[0-2])\$"
RE_IFACE='^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$'
RE_ID='^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$'
RE_HOST='^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$'
RE_PORT='^[1-9][0-9]{0,4}$'
RE_PATH='^/[A-Za-z0-9_./-]{0,254}$'
RE_POSITIVE='^[1-9][0-9]{0,3}$'
RE_PROFILE='^[a-z][a-z0-9_-]{0,31}$'
RE_TIME='^[0-9]+(\.[0-9]+)?(us|ms|s)$'
RE_LOSS='^([0-9]{1,2}(\.[0-9]+)?|100)%$'
RE_RATE='^[0-9]+(\.[0-9]+)?(bit|kbit|mbit|gbit)$'

log() { printf '%s %s: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$PROG" "$*" >&2 || true; }
warn() { log "WARN: $*"; }
die() { printf '%s: error: %s\n' "$PROG" "$1" >&2 || true; exit "${2:-$EXIT_USAGE}"; }
need() { [[ $2 =~ $1 ]] || die "invalid $3: $(printf '%q' "$2")"; }
now_epoch() { date +%s.%3N; }

format_command() {
  local out="" arg quoted
  for arg in "$@"; do
    printf -v quoted '%q' "$arg"
    out+="${out:+ }$quoted"
  done
  printf '%s\n' "$out"
}

run() {
  if [[ $DRY_RUN == 1 ]]; then format_command "$@"; else "$@"; fi
}

run_ok() {
  if [[ $DRY_RUN == 1 ]]; then format_command "$@"; return 0; fi
  "$@" || warn "command failed: $(format_command "$@")"
}

run_quiet() {
  if [[ $DRY_RUN == 1 ]]; then format_command "$@"; return 0; fi
  "$@" 2>/dev/null || true
}

write_file() {
  local path=$1 mode=$2 content tmp
  content=$(cat; printf x)
  content=${content%x}
  if [[ $DRY_RUN == 1 ]]; then
    printf "cat > %q <<'END'\n%sEND\n" "$path" "$content"
    format_command chmod "$mode" "$path"
    return 0
  fi
  mkdir -p "${path%/*}"
  tmp=$(mktemp "${path%/*}/.${path##*/}.XXXXXX")
  printf '%s' "$content" > "$tmp"
  chmod "$mode" "$tmp"
  mv -f "$tmp" "$path"
}

require_root() {
  [[ $DRY_RUN == 1 ]] && return 0
  [[ $(id -u) -eq 0 ]] || die "must run as root; use --dry-run to print the commands" "$EXIT_RUNTIME"
}

load_kv_file() {
  local file=$1 line key val n=0 k
  shift
  local -A allowed=()
  for k in "$@"; do allowed[$k]=1; done
  while IFS= read -r line || [[ -n $line ]]; do
    n=$((n + 1))
    line=${line%$'\r'}
    [[ $line =~ ^[[:space:]]*$ ]] && continue
    [[ $line =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]] || die "$file:$n: expected KEY=value"
    key=${BASH_REMATCH[1]}
    val=${BASH_REMATCH[2]}
    [[ -n ${allowed[$key]:-} ]] || die "$file:$n: unknown key $key"
    printf -v "$key" '%s' "$val"
  done < "$file"
}

CONF_KEYS=(WAN_A_IF WAN_B_IF WAN_A_ADDR WAN_B_ADDR WAN_A_NET WAN_B_NET OFFLOAD_OFF STATE_DIR
           TEXTFILE_DIR MQTT_ENV MQTT_PUBLISH_TIMEOUT_S INSTALL_DIR SYSTEMD_DIR SYSCTL_FILE)

load_config() {
  ROUTER_CONF=${ROUTER_CONF:-$ROUTER_DIR/router.conf}
  [[ -r $ROUTER_CONF ]] || die "cannot read $ROUTER_CONF"
  unset "${CONF_KEYS[@]}"
  load_kv_file "$ROUTER_CONF" "${CONF_KEYS[@]}"
  local k
  for k in "${CONF_KEYS[@]}"; do
    [[ -n ${!k+x} ]] || die "$ROUTER_CONF: missing $k"
  done
  [[ $WAN_A_IF == auto ]] || need "$RE_IFACE" "$WAN_A_IF" WAN_A_IF
  [[ $WAN_B_IF == auto ]] || need "$RE_IFACE" "$WAN_B_IF" WAN_B_IF
  need "$RE_IPV4" "$WAN_A_ADDR" WAN_A_ADDR
  need "$RE_IPV4" "$WAN_B_ADDR" WAN_B_ADDR
  need "$RE_CIDR" "$WAN_A_NET" WAN_A_NET
  need "$RE_CIDR" "$WAN_B_NET" WAN_B_NET
  need '^[01]$' "$OFFLOAD_OFF" OFFLOAD_OFF
  need "$RE_POSITIVE" "$MQTT_PUBLISH_TIMEOUT_S" MQTT_PUBLISH_TIMEOUT_S
  for k in STATE_DIR TEXTFILE_DIR MQTT_ENV INSTALL_DIR SYSTEMD_DIR SYSCTL_FILE; do
    need "$RE_PATH" "${!k}" "$k"
  done
}

resolve_iface() {
  local var=$1 addr=$2 placeholder=$3 name
  name=${!var}
  if [[ $name == auto ]]; then
    name=$(ip -o -4 addr show 2>/dev/null \
      | awk -v ip="$addr" '{split($4, a, "/"); if (a[1] == ip) { print $2; exit }}') || true
    if [[ -z $name ]]; then
      [[ $DRY_RUN == 1 ]] || die "no interface has address $addr; apply the netplan or set $var" "$EXIT_RUNTIME"
      name=$placeholder
    fi
  fi
  need "$RE_IFACE" "$name" "$var"
  printf -v "$var" '%s' "$name"
}

resolve_wan_ifaces() {
  resolve_iface WAN_A_IF "$WAN_A_ADDR" wan-a
  resolve_iface WAN_B_IF "$WAN_B_ADDR" wan-b
  [[ $WAN_A_IF != "$WAN_B_IF" ]] || die "WAN_A_IF and WAN_B_IF are the same interface ($WAN_A_IF)"
}

PROFILE_NAMES=()
declare -A P_DELAY=() P_JITTER=() P_DIST=() P_LOSS=() P_RATE=() P_ALIAS=()

load_profiles() {
  PROFILES_CONF=${PROFILES_CONF:-$ROUTER_DIR/profiles.conf}
  [[ -r $PROFILES_CONF ]] || die "cannot read $PROFILES_CONF"
  local f=$PROFILES_CONF line n=0 name delay jitter dist loss rate extra a
  while IFS= read -r line || [[ -n $line ]]; do
    n=$((n + 1))
    line=${line%$'\r'}
    [[ $line =~ ^[[:space:]]*$ ]] && continue
    name="" delay="" jitter="" dist="" loss="" rate="" extra=""
    read -r name delay jitter dist loss rate extra <<<"$line"
    if [[ $name == alias ]]; then
      [[ -n $jitter && -z $dist ]] || die "$f:$n: expected: alias <name> <profile>"
      [[ $delay =~ $RE_PROFILE && $jitter =~ $RE_PROFILE && $delay != clear ]] || die "$f:$n: invalid alias"
      P_ALIAS[$delay]=$jitter
      continue
    fi
    [[ -n $rate && -z $extra ]] || die "$f:$n: expected: name delay jitter distribution loss rate"
    [[ $name =~ $RE_PROFILE && $name != clear ]] || die "$f:$n: invalid profile name"
    [[ -z ${P_DELAY[$name]:-} ]] || die "$f:$n: duplicate profile $name"
    [[ $delay =~ $RE_TIME ]] || die "$f:$n: invalid delay"
    [[ $jitter == - || $jitter =~ $RE_TIME ]] || die "$f:$n: invalid jitter"
    [[ $dist == - || $dist == normal ]] || die "$f:$n: invalid distribution"
    [[ $dist == - || $jitter != - ]] || die "$f:$n: a distribution needs a jitter value"
    [[ $loss == - || $loss =~ $RE_LOSS ]] || die "$f:$n: invalid loss"
    [[ $rate == - || $rate =~ $RE_RATE ]] || die "$f:$n: invalid rate"
    PROFILE_NAMES+=("$name")
    P_DELAY[$name]=$delay P_JITTER[$name]=$jitter P_DIST[$name]=$dist
    P_LOSS[$name]=$loss P_RATE[$name]=$rate
  done < "$f"
  (( ${#PROFILE_NAMES[@]} > 0 )) || die "$f: no profiles defined"
  for a in "${!P_ALIAS[@]}"; do
    [[ -n ${P_DELAY[${P_ALIAS[$a]}]:-} ]] || die "$f: alias $a points to an unknown profile"
    [[ -z ${P_DELAY[$a]:-} ]] || die "$f: alias $a shadows a profile"
  done
}

resolve_profile() {
  local p=$1
  [[ $p =~ $RE_PROFILE ]] || return 1
  if [[ -n ${P_ALIAS[$p]:-} ]]; then p=${P_ALIAS[$p]}; fi
  [[ $p == clear || -n ${P_DELAY[$p]:-} ]] || return 1
  PROFILE=$p
}

netem_args() {
  local p=$1
  NETEM_ARGS=(netem delay "${P_DELAY[$p]}")
  if [[ ${P_JITTER[$p]} != - ]]; then NETEM_ARGS+=("${P_JITTER[$p]}"); fi
  if [[ ${P_DIST[$p]} != - ]]; then NETEM_ARGS+=(distribution "${P_DIST[$p]}"); fi
  if [[ ${P_LOSS[$p]} != - ]]; then NETEM_ARGS+=(loss "${P_LOSS[$p]}"); fi
  if [[ ${P_RATE[$p]} != - ]]; then NETEM_ARGS+=(rate "${P_RATE[$p]}"); fi
  return 0
}

apply_profile() {
  local iface=$1 p=$2
  run_quiet tc qdisc del dev "$iface" root
  forget_netem "$iface"
  if [[ $DRY_RUN != 1 ]] && tc qdisc show dev "$iface" | grep -q netem; then
    warn "netem is still on $iface"
    return 1
  fi
  [[ $p != clear ]] || return 0
  netem_args "$p"
  run tc qdisc add dev "$iface" root "${NETEM_ARGS[@]}" || return 1
  record_netem "$iface" "$p" "${P_DIST[$p]}"
}

netem_record_file() {
  printf '%s/netem.%s\n' "$STATE_DIR" "$1"
}

root_handle() {
  tc qdisc show dev "$1" root 2>/dev/null | awk '$1 == "qdisc" && $2 == "netem" { print $3; exit }'
}

record_netem() {
  local iface=$1 name=$2 dist=$3 handle
  [[ $DRY_RUN != 1 ]] || return 0
  handle=$(root_handle "$iface")
  [[ -n $handle ]] || { warn "no netem on $iface after the add"; return 1; }
  printf '%s %s %s\n' "$handle" "$name" "$dist" | write_file "$(netem_record_file "$iface")" 0644
}

forget_netem() {
  [[ $DRY_RUN != 1 ]] || return 0
  rm -f "$(netem_record_file "$1")"
}

netem_status() {
  local iface record qdisc first=1
  printf '{'
  for iface in "$WAN_A_IF" "$WAN_B_IF"; do
    record=""
    if [[ -r $(netem_record_file "$iface") ]]; then read -r record < "$(netem_record_file "$iface")" || true; fi
    [[ $record =~ ^[0-9a-f]+:\ [a-z0-9_-]+\ (-|normal)$ ]] || record=""
    qdisc=$(tc -j qdisc show dev "$iface" root 2>/dev/null) || qdisc=null
    [[ -n $qdisc ]] || qdisc=null
    (( first == 1 )) || printf ','
    first=0
    printf '"%s":{"record":"%s","qdisc":%s}' "$iface" "$record" "$qdisc"
  done
  printf '}\n'
}

saved_profile() {
  local p=clear f=$STATE_DIR/profile
  if [[ -r $f ]]; then read -r p < "$f" || [[ -n $p ]] || p=clear; fi
  p=${p%$'\r'}
  if ! resolve_profile "$p"; then
    warn "ignoring invalid state in $f"
    PROFILE=clear
  fi
}

save_profile() {
  printf '%s\n' "$1" | write_file "$STATE_DIR/profile" 0644
}

check_outage_marker() {
  [[ $DRY_RUN != 1 ]] || return 0
  local marker=$STATE_DIR/outage pid="" mode="" iface=""
  [[ -e $marker ]] || return 0
  read -r pid mode iface < "$marker" || true
  if [[ $pid =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
    die "an outage is active (pid $pid)" "$EXIT_OUTAGE_ACTIVE"
  fi
  warn "stale outage marker (pid $pid, mode $mode, iface $iface): restoring the link"
  if [[ $iface =~ $RE_IFACE ]]; then
    run_ok ip link set dev "$iface" up
    saved_profile
    apply_profile "$iface" "$PROFILE" || warn "cannot restore profile $PROFILE on $iface"
  fi
  rm -f "$marker"
}

guard_ruleset() {
  local wans="{ \"$WAN_A_IF\", \"$WAN_B_IF\" }"
  cat <<RULES
table inet agri_guard
delete table inet agri_guard
table inet agri_guard {
	chain guard_fwd {
		type filter hook forward priority 0; policy accept;
		iifname $wans oifname != $wans counter reject with icmpx type no-route
		iifname != $wans oifname $wans counter drop
	}
	chain out {
		type filter hook output priority 0; policy accept;
		ip daddr { $WAN_A_NET, $WAN_B_NET } oifname != $wans counter reject with icmpx type no-route
	}
}
RULES
}

acct_ruleset() {
  local a=\"$WAN_A_IF\" b=\"$WAN_B_IF\"
  cat <<RULES
table inet agri_acct
delete table inet agri_acct
table inet agri_acct {
	counter rx_wan_a { }
	counter tx_wan_a { }
	counter rx_wan_b { }
	counter tx_wan_b { }
	chain pre {
		type filter hook prerouting priority -150; policy accept;
		iifname $a counter name "rx_wan_a"
		iifname $b counter name "rx_wan_b"
	}
	chain post {
		type filter hook postrouting priority -150; policy accept;
		oifname $a counter name "tx_wan_a"
		oifname $b counter name "tx_wan_b"
	}
}
RULES
}

nft_apply() {
  if [[ $DRY_RUN == 1 ]]; then
    printf "nft -f - <<'END'\n%s\nEND\n" "$1"
  else
    nft -f - <<<"$1"
  fi
}

allow_wan_forwarding() {
  local in out
  for in in "$WAN_A_IF" "$WAN_B_IF"; do
    out=$WAN_B_IF
    [[ $in == "$WAN_A_IF" ]] || out=$WAN_A_IF
    if [[ $DRY_RUN == 1 ]] || ! iptables -C FORWARD -i "$in" -o "$out" -j ACCEPT 2>/dev/null; then
      run iptables -I FORWARD 1 -i "$in" -o "$out" -j ACCEPT
    fi
  done
}

offloads_off() {
  [[ $OFFLOAD_OFF == 1 ]] || return 0
  local iface
  for iface in "$WAN_A_IF" "$WAN_B_IF"; do
    run_ok ethtool -K "$iface" gro off gso off tso off
  done
}
