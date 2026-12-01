#!/usr/bin/env bash

APT_CAMPAIGN_FILE="/etc/apt/apt.conf.d/52agri-campaign"
NEEDRESTART_CAMPAIGN_FILE="/etc/needrestart/conf.d/agri-campaign.conf"

campaign_mode_step() {
  local mode="$1" work="$2"
  if [ -z "$mode" ]; then
    info "no --campaign-mode, unattended-upgrades left as it is"
    return 0
  fi
  if [ "$mode" = on ]; then
    printf '%s\n' 'Unattended-Upgrade::Automatic-Reboot "false";' 'Unattended-Upgrade::Automatic-Reboot-WithUsers "false";' 'APT::Periodic::Unattended-Upgrade "0";' > "$work/apt-campaign"
    printf '%s\n' "\$nrconf{restart} = 'l';" > "$work/needrestart-campaign"
    install_if_changed "$work/apt-campaign" "$APT_CAMPAIGN_FILE" 0644 || true
    install_if_changed "$work/needrestart-campaign" "$NEEDRESTART_CAMPAIGN_FILE" 0644 || true
    run systemctl disable --now apt-daily-upgrade.timer
    run systemctl mask apt-daily-upgrade.timer
    info "campaign mode on: no automatic upgrade, no automatic reboot, needrestart only lists services"
    return 0
  fi
  local target
  for target in "$APT_CAMPAIGN_FILE" "$NEEDRESTART_CAMPAIGN_FILE"; do
    if [ -f "$ROOT$target" ]; then
      info "removing: $target"
      run rm -f "$ROOT$target"
    else
      info "absent: $target"
    fi
  done
  run systemctl unmask apt-daily-upgrade.timer
  run systemctl enable --now apt-daily-upgrade.timer
  info "campaign mode off: unattended-upgrades back to the Ubuntu defaults"
}
