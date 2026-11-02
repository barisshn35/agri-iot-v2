#!/usr/bin/env bash
source "$(dirname "$(readlink -f "$0")")/lib/common.sh"

PACKAGES=(iproute2 nftables iptables ethtool mosquitto-clients)
SCRIPTS=(setup-router.sh wan-profile.sh outage.sh traffic-counters.sh boot.sh)
UNITS=(agri-router-boot.service agri-router-exporter.service agri-router-exporter.timer)

usage() {
  cat <<TEXT
Usage: $PROG [--dry-run] [--config FILE] [--install-deps] [--no-enable]

Run once on the Router VM after the netplan gives wan-a and wan-b their addresses.
  --install-deps  apt-get install ${PACKAGES[*]} and the netem kernel module package
  --no-enable     install the files but do not start the systemd units
Exit codes: 0 done, 1 runtime failure, 2 invalid arguments.
TEXT
}

sysctl_conf() {
  cat <<TEXT
net.ipv4.ip_forward = 1
net.ipv4.conf.all.send_redirects = 0
net.ipv4.conf.default.send_redirects = 0
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.default.accept_redirects = 0
net.ipv6.conf.all.forwarding = 0
TEXT
}

install_files() {
  local f
  run install -d -m 0755 "$INSTALL_DIR" "$INSTALL_DIR/lib" "$STATE_DIR" "$TEXTFILE_DIR" "${MQTT_ENV%/*}" "$SYSTEMD_DIR"
  for f in "${SCRIPTS[@]}"; do
    run install -m 0755 "$ROUTER_DIR/$f" "$INSTALL_DIR/$f"
  done
  run install -m 0644 "$ROUTER_DIR/lib/common.sh" "$INSTALL_DIR/lib/common.sh"
  run install -m 0644 "$ROUTER_DIR/profiles.conf" "$INSTALL_DIR/profiles.conf"
  if [[ $DRY_RUN == 1 || ! -e $INSTALL_DIR/router.conf ]]; then
    run install -m 0644 "$ROUTER_DIR/router.conf" "$INSTALL_DIR/router.conf"
  fi
  if [[ $DRY_RUN == 1 || ! -e $MQTT_ENV ]]; then
    run install -m 0600 "$ROUTER_DIR/mqtt.env.example" "$MQTT_ENV"
  fi
  for f in "${UNITS[@]}"; do
    run install -m 0644 "$ROUTER_DIR/systemd/$f" "$SYSTEMD_DIR/$f"
  done
}

main() {
  local deps=0 enable=1
  while (( $# > 0 )); do
    case $1 in
      --dry-run) DRY_RUN=1 ;;
      --install-deps) deps=1 ;;
      --no-enable) enable=0 ;;
      --config) [[ $# -ge 2 ]] || { usage >&2; exit "$EXIT_USAGE"; }; ROUTER_CONF=$2; shift ;;
      -h|--help) usage; exit 0 ;;
      *) usage >&2; exit "$EXIT_USAGE" ;;
    esac
    shift
  done
  load_config
  load_profiles
  require_root
  resolve_wan_ifaces

  if [[ $deps == 1 ]]; then
    run apt-get install -y "${PACKAGES[@]}" "linux-modules-extra-$(uname -r)"
  fi
  run modprobe sch_netem
  sysctl_conf | write_file "$SYSCTL_FILE" 0644
  run sysctl -p "$SYSCTL_FILE"
  install_files
  run systemctl daemon-reload
  if [[ $enable == 1 ]]; then
    run systemctl enable agri-router-boot.service agri-router-exporter.timer
    run systemctl restart agri-router-boot.service
    run systemctl start agri-router-exporter.timer
  fi
  log "router set up: wan-a=$WAN_A_IF wan-b=$WAN_B_IF"
}

main "$@"
