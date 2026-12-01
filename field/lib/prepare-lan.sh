#!/usr/bin/env bash

TEMPLATES="$FIELD_DIR/templates"
INFRA_DIR="$REPO_DIR/infra"
source "$FIELD_DIR/lib/campaign-mode.sh"
source "$FIELD_DIR/lib/rapl.sh"

VALUES="$(PYTHONPATH="$INFRA_DIR" "${PYTHON:-python3}" -m agri_infra.inventory export "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}" | tr -d '\r')"
eval "$VALUES"
HUB_IP="$HUB_FIELD_IP"
PREFIX="${HUB_FIELD_CIDR#*/}"
GATEWAY="$HUB_FIELD_GATEWAY"
[[ "$GATEWAY" =~ $RE_IPV4 ]] || { echo "error: field_hub.field_gateway is missing in the inventory" >&2; exit 2; }
if [ -n "$HUB_DHCP_POOL" ]; then
  read -r POOL_LOW POOL_HIGH <<< "$HUB_DHCP_POOL"
  for pair in $HUB_NODE_IPS; do
    last="${pair##*.}"
    if [ "$last" -ge "$POOL_LOW" ] && [ "$last" -le "$POOL_HIGH" ]; then
      echo "error: ${pair%%=*} ${pair#*=} is inside the DHCP pool .$POOL_LOW-.$POOL_HIGH of the inventory, keep the reservations outside the pool" >&2
      exit 2
    fi
  done
fi
[ "$DRY_RUN" -eq 1 ] || require_root

CLOUD_ADDRESS="$CLOUD_ADDRESS_ARG"
if [ -z "$CLOUD_ADDRESS" ]; then
  CLOUD_ADDRESS="$(env_value "$HUB_ENV_FILE" UPSTREAM_MQTT_HOST)"
fi
if [ -n "$CLOUD_ADDRESS" ] && [[ ! "$CLOUD_ADDRESS" =~ $RE_IPV4 ]]; then
  CLOUD_ADDRESS="$(resolve_cloud_address "$CLOUD_ADDRESS")"
fi
if [ -z "$CLOUD_ADDRESS" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    CLOUD_ADDRESS="<cloud address>"
  else
    echo "error: no Cloud address: set UPSTREAM_MQTT_HOST in $HUB_ENV_FILE or give --cloud-address" >&2
    exit 2
  fi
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
render() {
  sed -e "s|@FIELD_IF@|$FIELD_IF|g" -e "s|@HUB_IP@|$HUB_IP|g" -e "s|@PREFIX@|$PREFIX|g" -e "s|@GATEWAY@|$GATEWAY|g" "$1"
}
service_active() {
  systemctl is-active --quiet "$1" 2>/dev/null || systemctl is-enabled --quiet "$1" 2>/dev/null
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

step "2/11 Hub packages, field_ap $FIELD_AP: no hostapd, no dnsmasq"
MISSING=()
for package in nftables mosquitto-clients wireguard-tools conntrack openssh-client; do
  dpkg -s "$package" >/dev/null 2>&1 || MISSING+=("$package")
done
if [ "${#MISSING[@]}" -eq 0 ]; then
  info "all present"
else
  run apt-get update -q
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${MISSING[@]}"
fi
for service in hostapd dnsmasq; do
  if service_active "$service"; then
    info "$service is enabled from an older setup, the MikroTik serves Wi-Fi and DHCP now"
    run systemctl disable --now "$service"
  else
    info "$service not in use"
  fi
done

step "3/11 Sleep, lid close and console blanking"
if install_if_changed "$TEMPLATES/logind-agri.conf" /etc/systemd/logind.conf.d/agri-hub.conf 0644; then
  run systemctl restart systemd-logind
fi
run systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
if install_if_changed "$TEMPLATES/grub-console.cfg" /etc/default/grub.d/agri-console.cfg 0644; then
  run update-grub
  info "consoleblank=60 takes effect after the next reboot"
fi

step "4/11 avahi off"
run systemctl disable --now avahi-daemon.service avahi-daemon.socket
run systemctl mask avahi-daemon.service avahi-daemon.socket

step "5/11 Static address $HUB_IP/$PREFIX on $FIELD_IF, gateway $GATEWAY, IPv6 off"
render "$TEMPLATES/netplan-field.yaml.tmpl" > "$WORK/netplan.yaml"
NETPLAN_CHANGED=0
if install_if_changed "$WORK/netplan.yaml" /etc/netplan/60-agri-field.yaml 0600; then NETPLAN_CHANGED=1; fi
printf 'network: {config: disabled}\n' > "$WORK/cloud-init-network"
install_if_changed "$WORK/cloud-init-network" /etc/cloud/cloud.cfg.d/99-agri-disable-network-config.cfg 0644 || true
render "$TEMPLATES/sysctl-field.conf.tmpl" > "$WORK/sysctl.conf"
if install_if_changed "$WORK/sysctl.conf" /etc/sysctl.d/60-agri-field.conf 0644; then
  run sysctl --system
fi
if [ "$APPLY_NETWORK" -eq 1 ]; then
  run netplan generate
  run netplan apply
elif [ "$NETPLAN_CHANGED" -eq 1 ]; then
  info "MANUAL: run 'sudo netplan apply' on the console of the hub, an SSH session over $FIELD_IF may drop, or run prepare-hub.sh again with --apply-network"
else
  info "netplan unchanged, nothing to apply"
fi

step "6/11 chrony: client of Monitoring, server for the field network"
if [ "$SKIP_BASE" -eq 1 ]; then
  info "skipped"
else
  CHRONY_ARGS=(server --allow "$HUB_FIELD_CIDR" --upstream "server $HUB_MONITOR_SOURCE iburst")
  [ "$DRY_RUN" -eq 0 ] || CHRONY_ARGS+=(--dry-run)
  bash "$INFRA_DIR/chrony/setup.sh" "${CHRONY_ARGS[@]}" | sed 's/^/    /'
fi

step "7/11 Firewall: one NIC, ufw and DOCKER-USER"
FIREWALL_ARGS=(hub --field-ap "$FIELD_AP" --field-if "$FIELD_IF" --cloud-address "$CLOUD_ADDRESS" "${INVENTORY_ARGS[@]+"${INVENTORY_ARGS[@]}"}")
[ "$DRY_RUN" -eq 0 ] || FIREWALL_ARGS+=(--dry-run)
bash "$INFRA_DIR/firewall-role.sh" "${FIREWALL_ARGS[@]}" | sed 's/^/    /'
if [ "$DRY_RUN" -eq 0 ] && ufw status 2>/dev/null | grep -q "^Status: active"; then
  info "ufw already active"
else
  run ufw --force enable
fi

step "8/11 Docker starts after the network and the tunnel"
if install_if_changed "$TEMPLATES/docker-after-lan-network.conf" /etc/systemd/system/docker.service.d/agri-hub.conf 0644; then
  run systemctl daemon-reload
fi
if [ -f "$ROOT/etc/wireguard/wg0.conf" ]; then
  run systemctl enable --now wg-quick@wg0
else
  info "MANUAL: /etc/wireguard/wg0.conf not found. Follow docs/field-system.md, section Manual steps"
fi

step "9/11 Package energy counter (RAPL) for the orchestrator"
rapl_step

step "10/11 sudo for the orchestrator: fault.sh, wan-counter.sh and cpu-governor.sh only"
FIELD_SUDOERS="/etc/sudoers.d/agri-field"
if [ -z "$ORCHESTRATOR_USER" ]; then
  info "no --orchestrator-user, $FIELD_SUDOERS not written"
else
  [[ "$FIELD_DIR" =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo "error: the repository path $FIELD_DIR has characters a sudoers rule cannot hold, clone it under a plain path" >&2; exit 2; }
  for script in fault.sh wan-counter.sh cpu-governor.sh; do
    [ -x "$FIELD_DIR/$script" ] || run chmod 0755 "$FIELD_DIR/$script"
  done
  printf '%s ALL=(root) NOPASSWD: %s, %s, %s\n' "$ORCHESTRATOR_USER" "$FIELD_DIR/fault.sh" "$FIELD_DIR/wan-counter.sh" "$FIELD_DIR/cpu-governor.sh" > "$WORK/sudoers-field"
  sed 's/^/    rule: /' "$WORK/sudoers-field"
  run visudo -c -q -f "$WORK/sudoers-field"
  install_if_changed "$WORK/sudoers-field" "$FIELD_SUDOERS" 0440 || true
  info "the orchestrator calls these paths; hub_repo_dir in env-field.yml must point to $REPO_DIR"
fi

step "11/11 Campaign mode"
campaign_mode_step "$CAMPAIGN_MODE" "$WORK"

step "done"
info "The MikroTik $GATEWAY routes the hub to the internet; the nodes have no route out (agri-field.rsc)"
[ "$DRY_RUN" -eq 0 ] || info "dry-run: nothing was changed"
