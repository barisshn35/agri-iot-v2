#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/common.sh"

TEMPLATES="$FIELD_DIR/templates"
INFRA_DIR="$REPO_DIR/infra"
ROOT="${FIELD_ROOT:-}"

usage() {
  cat >&2 <<'USAGE'
usage: prepare-hub.sh --wifi-if IF --uplink-if IF [--psk-file FILE] [--channel 1-13] [--n1-mac MAC] [--n2-mac MAC]
                      [--ssh-pubkey-file FILE] [--admin-user NAME] [--orchestrator-user NAME] [--inventory FILE] [--skip-base] [--force]
                      [--campaign-mode on|off] [--dry-run]
       prepare-hub.sh --field-ap mikrotik|external --field-if IF [--apply-network] [--campaign-mode on|off] [--cloud-address IP]
                      [--ssh-pubkey-file FILE] [--admin-user NAME] [--orchestrator-user NAME] [--inventory FILE] [--skip-base] [--force] [--dry-run]
USAGE
}

FIELD_AP=hostapd
FIELD_IF=""
APPLY_NETWORK=0
CAMPAIGN_MODE=""
CLOUD_ADDRESS_ARG=""
WIFI_IF=""
UPLINK_IF=""
PSK_FILE=""
CHANNEL=6
N1_MAC=""
N2_MAC=""
SSH_PUBKEY_FILE=""
ADMIN_USER=""
ORCHESTRATOR_USER=""
IW_BIN="/usr/sbin/iw"
SUDOERS_FILE="/etc/sudoers.d/agri-field-iw"
INVENTORY_ARGS=()
SKIP_BASE=0
FORCE=0
DRY_RUN=0
while [ $# -gt 0 ]; do
  case "$1" in
    --wifi-if) WIFI_IF="${2:?--wifi-if needs a value}"; shift 2 ;;
    --uplink-if) UPLINK_IF="${2:?--uplink-if needs a value}"; shift 2 ;;
    --psk-file) PSK_FILE="${2:?--psk-file needs a value}"; shift 2 ;;
    --channel) CHANNEL="${2:?--channel needs a value}"; shift 2 ;;
    --n1-mac) N1_MAC="${2:?--n1-mac needs a value}"; shift 2 ;;
    --n2-mac) N2_MAC="${2:?--n2-mac needs a value}"; shift 2 ;;
    --ssh-pubkey-file) SSH_PUBKEY_FILE="${2:?--ssh-pubkey-file needs a value}"; shift 2 ;;
    --admin-user) ADMIN_USER="${2:?--admin-user needs a value}"; shift 2 ;;
    --orchestrator-user) ORCHESTRATOR_USER="${2:?--orchestrator-user needs a value}"; shift 2 ;;
    --inventory) INVENTORY_ARGS=(--inventory "${2:?--inventory needs a value}"); shift 2 ;;
    --skip-base) SKIP_BASE=1; shift ;;
    --force) FORCE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --field-ap) FIELD_AP="${2:?--field-ap needs a value}"; shift 2 ;;
    --field-if) FIELD_IF="${2:?--field-if needs a value}"; shift 2 ;;
    --apply-network) APPLY_NETWORK=1; shift ;;
    --campaign-mode) CAMPAIGN_MODE="${2:?--campaign-mode needs on or off}"; shift 2 ;;
    --cloud-address) CLOUD_ADDRESS_ARG="${2:?--cloud-address needs a value}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done
case "$FIELD_AP" in
  hostapd|mikrotik|external) ;;
  *) echo "error: --field-ap must be hostapd, mikrotik or external" >&2; exit 2 ;;
esac
case "$CAMPAIGN_MODE" in
  ""|on|off) ;;
  *) echo "error: --campaign-mode must be on or off" >&2; exit 2 ;;
esac
[ -z "$ORCHESTRATOR_USER" ] || [[ "$ORCHESTRATOR_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || { echo "error: bad --orchestrator-user name" >&2; exit 2; }
if [ "$FIELD_AP" != hostapd ]; then
  [[ "$FIELD_IF" =~ $RE_IFACE ]] || { echo "error: --field-if is required with --field-ap $FIELD_AP" >&2; usage; exit 2; }
  for option in "$WIFI_IF" "$UPLINK_IF" "$PSK_FILE" "$N1_MAC" "$N2_MAC"; do
    [ -z "$option" ] || { echo "error: --wifi-if, --uplink-if, --psk-file, --n1-mac and --n2-mac are for --field-ap hostapd; node MACs live in env-field.yml and on the MikroTik" >&2; exit 2; }
  done
  source "$FIELD_DIR/lib/prepare-lan.sh"
  exit 0
fi
[ -z "$FIELD_IF" ] && [ "$APPLY_NETWORK" -eq 0 ] || { echo "error: --field-if and --apply-network are for --field-ap mikrotik or external" >&2; exit 2; }
[[ "$WIFI_IF" =~ $RE_IFACE ]] || { echo "error: --wifi-if is required" >&2; usage; exit 2; }
[[ "$UPLINK_IF" =~ $RE_IFACE ]] || { echo "error: --uplink-if is required" >&2; usage; exit 2; }
[ "$WIFI_IF" != "$UPLINK_IF" ] || { echo "error: the Wi-Fi and uplink interfaces must differ" >&2; exit 2; }
[[ "$CHANNEL" =~ ^([1-9]|1[0-3])$ ]] || { echo "error: --channel must be 1 to 13" >&2; exit 2; }
[ -z "$ORCHESTRATOR_USER" ] || [[ "$ORCHESTRATOR_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || { echo "error: bad --orchestrator-user name" >&2; exit 2; }
for mac in "$N1_MAC" "$N2_MAC"; do
  [ -z "$mac" ] || [[ "$mac" =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$ ]] || { echo "error: bad MAC address" >&2; exit 2; }
done

VALUES="$(PYTHONPATH="$INFRA_DIR" "${PYTHON:-python3}" -m agri_infra.inventory export "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}" | tr -d '\r')"
eval "$VALUES"
HUB_IP="$HUB_FIELD_IP"
PREFIX="${HUB_FIELD_CIDR#*/}"
NET_BASE="${HUB_IP%.*}"

netplan_names_wifi() {
  awk -v want="$WIFI_IF" '
    { first = match($0, /[^ ]/) - 1 }
    first < 0 || index($1, sprintf("%c", 35)) == 1 { next }
    $1 == "wifis:" { inside = 1; base = first; next }
    inside && first <= base { inside = 0 }
    inside && ($1 == want ":" || $1 == "\"" want "\":") { found = 1 }
    END { exit found ? 0 : 1 }
  ' "$1"
}

for netplan_file in "$ROOT"/etc/netplan/*.yaml "$ROOT"/etc/netplan/*.yml; do
  [ -f "$netplan_file" ] || continue
  if netplan_names_wifi "$netplan_file"; then
    echo "error: ${netplan_file#"$ROOT"} configures $WIFI_IF under wifis:, so netplan would start wpa_supplicant on the access point interface" >&2
    echo "error: remove $WIFI_IF from wifis: in that file, run 'sudo netplan apply', then run prepare-hub.sh again" >&2
    exit 1
  fi
done

HOSTAPD_CONF="$ROOT/etc/hostapd/hostapd.conf"
if [ "$DRY_RUN" -eq 0 ]; then
  require_root
  if [ -z "$PSK_FILE" ] && [ ! -f "$HOSTAPD_CONF" ]; then
    echo "error: give --psk-file, a file with the Wi-Fi password on one line" >&2
    exit 2
  fi
fi
PSK=""
if [ -n "$PSK_FILE" ]; then
  [ -r "$PSK_FILE" ] || { echo "error: cannot read $PSK_FILE" >&2; exit 2; }
  PSK="$(head -n 1 "$PSK_FILE" | tr -d '\r')"
  [ "${#PSK}" -ge 8 ] && [ "${#PSK}" -le 63 ] || { echo "error: a WPA2 password has 8 to 63 characters" >&2; exit 2; }
  case "$PSK" in
    *[!A-Za-z0-9._~@%+=:,-]*) echo "error: the Wi-Fi password may use only letters, digits and ._~@%+=:,-" >&2; exit 2 ;;
  esac
fi
FIELD_SSID="$(env_value "$HUB_ENV_FILE" FIELD_SSID)"
if [ -z "$FIELD_SSID" ]; then
  if [ "$DRY_RUN" -eq 0 ]; then
    echo "error: FIELD_SSID is empty in $HUB_ENV_FILE; set it to the SSID of the field network, the same as WIFI_SSID in firmware/include/secrets.h" >&2
    exit 2
  fi
  echo "warning: FIELD_SSID is empty in $HUB_ENV_FILE, the dry run shows <FIELD_SSID>; a real run stops here" >&2
  FIELD_SSID="<FIELD_SSID>"
else
  [ "${#FIELD_SSID}" -le 32 ] || { echo "error: FIELD_SSID has at most 32 characters" >&2; exit 2; }
  case "$FIELD_SSID" in
    *[!A-Za-z0-9\ ._~@%+=:,-]*) echo "error: FIELD_SSID may use only letters, digits, space and ._~@%+=:,-" >&2; exit 2 ;;
  esac
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '    [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

render() {
  sed -e "s|@WIFI_IF@|$WIFI_IF|g" -e "s|@CHANNEL@|$CHANNEL|g" -e "s|@HUB_IP@|$HUB_IP|g" -e "s|@PREFIX@|$PREFIX|g" \
    -e "s|@RANGE_START@|$NET_BASE.100|g" -e "s|@RANGE_END@|$NET_BASE.150|g" "$1"
}

render_dnsmasq() {
  render "$TEMPLATES/dnsmasq.conf.tmpl"
  [ -z "$N1_MAC" ] || printf 'dhcp-host=%s,%s.10,n1\n' "$N1_MAC" "$NET_BASE"
  [ -z "$N2_MAC" ] || printf 'dhcp-host=%s,%s.11,n2\n' "$N2_MAC" "$NET_BASE"
}

install_if_changed() {
  local source_file="$1" target="$ROOT$2" mode="$3"
  if [ -f "$target" ] && cmp -s "$source_file" "$target"; then
    info "unchanged: $2"
    return 1
  fi
  info "writing: $2"
  run install -D -m "$mode" "$source_file" "$target"
  return 0
}

step "1/11 Base template: Docker, node_exporter, SSH keys"
if [ "$SKIP_BASE" -eq 1 ]; then
  info "skipped"
else
  BASE_ARGS=(--ntp-server "$HUB_IP" --mgmt-cidr "$HUB_FIELD_CIDR")
  [ -z "$ADMIN_USER" ] || BASE_ARGS+=(--admin-user "$ADMIN_USER")
  [ -z "$SSH_PUBKEY_FILE" ] || BASE_ARGS+=(--ssh-pubkey-file "$SSH_PUBKEY_FILE")
  [ "$FORCE" -eq 0 ] || BASE_ARGS+=(--force)
  [ "$DRY_RUN" -eq 0 ] || BASE_ARGS+=(--dry-run)
  bash "$INFRA_DIR/template/prepare.sh" "${BASE_ARGS[@]}" | sed 's/^/    /'
fi

step "2/11 Hub packages"
MISSING=()
for package in hostapd dnsmasq nftables mosquitto-clients wireguard-tools iw; do
  dpkg -s "$package" >/dev/null 2>&1 || MISSING+=("$package")
done
DNSMASQ_WRITTEN=0
render_dnsmasq > "$WORK/dnsmasq.conf"
if [ "${#MISSING[@]}" -eq 0 ]; then
  info "all present"
else
  case " ${MISSING[*]} " in
    *" dnsmasq "*)
      info "dnsmasq configuration first, so the package starts with port=0 and leaves port 53 to systemd-resolved"
      if install_if_changed "$WORK/dnsmasq.conf" /etc/dnsmasq.d/agri-field.conf 0644; then DNSMASQ_WRITTEN=1; fi
      ;;
  esac
  run apt-get update -q
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${MISSING[@]}"
fi

step "3/11 Sleep and lid close disabled"
if install_if_changed "$TEMPLATES/logind-agri.conf" /etc/systemd/logind.conf.d/agri-hub.conf 0644; then
  run systemctl restart systemd-logind
fi
run systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target

step "4/11 NetworkManager leaves $WIFI_IF alone"
render "$TEMPLATES/nm-unmanaged.conf.tmpl" > "$WORK/nm.conf"
if install_if_changed "$WORK/nm.conf" /etc/NetworkManager/conf.d/agri-field.conf 0644; then
  if command -v nmcli >/dev/null 2>&1; then
    run systemctl reload NetworkManager
  fi
fi

step "5/11 Static address $HUB_IP/$PREFIX on $WIFI_IF"
render "$TEMPLATES/10-agri-field.network.tmpl" > "$WORK/field.network"
if install_if_changed "$WORK/field.network" /etc/systemd/network/10-agri-field.network 0644; then
  run systemctl restart systemd-networkd
fi
run systemctl enable --now systemd-networkd

step "6/11 Access point $FIELD_SSID, WPA2, 2.4 GHz, channel $CHANNEL, country TR"
render "$TEMPLATES/hostapd.conf.tmpl" | awk -v ssid="$FIELD_SSID" '{ sub(/@SSID@/, ssid); print }' > "$WORK/hostapd.conf"
HOSTAPD_READY=1
if [ -n "$PSK" ]; then
  awk -v psk="$PSK" '{ sub(/@PSK@/, psk); print }' "$WORK/hostapd.conf" > "$WORK/hostapd.final"
elif [ -f "$HOSTAPD_CONF" ]; then
  sed -n 's/^wpa_passphrase=//p' "$HOSTAPD_CONF" > "$WORK/psk"
  awk -v psk="$(cat "$WORK/psk")" '{ sub(/@PSK@/, psk); print }' "$WORK/hostapd.conf" > "$WORK/hostapd.final"
else
  HOSTAPD_READY=0
  info "no password given, the dry run does not write $HOSTAPD_CONF"
fi
if [ "$HOSTAPD_READY" -eq 1 ] && install_if_changed "$WORK/hostapd.final" /etc/hostapd/hostapd.conf 0600; then
  run systemctl restart hostapd
fi
printf 'DAEMON_CONF="/etc/hostapd/hostapd.conf"\n' > "$WORK/default-hostapd"
install_if_changed "$WORK/default-hostapd" /etc/default/hostapd 0644 || true
run systemctl unmask hostapd
run systemctl enable hostapd

step "7/11 DHCP: fixed leases, no gateway, no DNS"
[ -n "$N1_MAC" ] || info "no --n1-mac yet, N1 gets a lease from the range until it is given"
[ -n "$N2_MAC" ] || info "no --n2-mac yet, N2 gets a lease from the range until it is given"
if install_if_changed "$WORK/dnsmasq.conf" /etc/dnsmasq.d/agri-field.conf 0644 || [ "$DNSMASQ_WRITTEN" -eq 1 ]; then
  run systemctl restart dnsmasq
fi
run systemctl enable dnsmasq

step "8/11 chrony: client of Monitoring, server for the field network"
if [ "$SKIP_BASE" -eq 1 ]; then
  info "skipped"
else
  CHRONY_ARGS=(server --allow "$HUB_FIELD_CIDR" --upstream "server $HUB_MONITOR_SOURCE iburst")
  [ "$DRY_RUN" -eq 0 ] || CHRONY_ARGS+=(--dry-run)
  bash "$INFRA_DIR/chrony/setup.sh" "${CHRONY_ARGS[@]}" | sed 's/^/    /'
fi

step "9/11 Firewall: ufw and DOCKER-USER"
FIREWALL_ARGS=(hub --wifi-if "$WIFI_IF" --uplink-if "$UPLINK_IF" "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}")
[ "$DRY_RUN" -eq 0 ] || FIREWALL_ARGS+=(--dry-run)
bash "$INFRA_DIR/firewall-role.sh" "${FIREWALL_ARGS[@]}" | sed 's/^/    /'
if [ "$DRY_RUN" -eq 0 ] && ufw status 2>/dev/null | grep -q "^Status: active"; then
  info "ufw already active"
else
  run ufw --force enable
fi

step "10/11 Docker starts after the addresses it publishes on"
if install_if_changed "$TEMPLATES/docker-after-hub-network.conf" /etc/systemd/system/docker.service.d/agri-hub.conf 0644; then
  run systemctl daemon-reload
fi
if [ -f "$ROOT/etc/wireguard/wg0.conf" ]; then
  run systemctl enable --now wg-quick@wg0
else
  info "MANUAL: /etc/wireguard/wg0.conf not found. Follow docs/field-system.md, section Manual steps"
fi

step "11/11 sudo for the orchestrator: Wi-Fi transmit power and station list only"
if [ -z "$ORCHESTRATOR_USER" ]; then
  info "no --orchestrator-user, $SUDOERS_FILE not written"
else
  printf '%s ALL=(root) NOPASSWD: %s dev %s set txpower fixed *, %s dev %s set txpower auto, %s dev %s station dump\n' \
    "$ORCHESTRATOR_USER" "$IW_BIN" "$WIFI_IF" "$IW_BIN" "$WIFI_IF" "$IW_BIN" "$WIFI_IF" > "$WORK/sudoers-iw"
  sed 's/^/    rule: /' "$WORK/sudoers-iw"
  run visudo -c -q -f "$WORK/sudoers-iw"
  install_if_changed "$WORK/sudoers-iw" "$SUDOERS_FILE" 0440 || true
fi

if [ -n "$CAMPAIGN_MODE" ]; then
  step "Campaign mode"
  source "$FIELD_DIR/lib/campaign-mode.sh"
  campaign_mode_step "$CAMPAIGN_MODE" "$WORK"
fi

step "done"
info "Nothing NATs the field network: $HUB_FIELD_CIDR has no route out"
[ "$DRY_RUN" -eq 0 ] || info "dry-run: nothing was changed"
exit 0
