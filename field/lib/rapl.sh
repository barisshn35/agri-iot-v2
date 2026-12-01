#!/usr/bin/env bash

RAPL_GROUP=agri-power
RAPL_RULE=/etc/udev/rules.d/60-agri-rapl.rules

rapl_step() {
  local zones=()
  local zone
  for zone in "$ROOT"/sys/class/powercap/intel-rapl:*; do
    [ -e "$zone/energy_uj" ] && zones+=("$zone")
  done
  if [ "${#zones[@]}" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then
    info "no /sys/class/powercap/intel-rapl:* on this machine, hub-power.py records the battery only"
    return 0
  fi
  sed "s|@GROUP@|$RAPL_GROUP|g" "$TEMPLATES/rapl.rules.tmpl" > "$WORK/rapl.rules"
  if getent group "$RAPL_GROUP" >/dev/null 2>&1; then
    info "group $RAPL_GROUP present"
  else
    run groupadd --system "$RAPL_GROUP"
  fi
  if [ -n "$ORCHESTRATOR_USER" ]; then
    if id -nG "$ORCHESTRATOR_USER" 2>/dev/null | tr ' ' '\n' | grep -qx "$RAPL_GROUP"; then
      info "$ORCHESTRATOR_USER already in $RAPL_GROUP"
    else
      run usermod -aG "$RAPL_GROUP" "$ORCHESTRATOR_USER"
    fi
  else
    info "no --orchestrator-user, add the orchestrator account to $RAPL_GROUP by hand"
  fi
  if install_if_changed "$WORK/rapl.rules" "$RAPL_RULE" 0644; then
    run udevadm control --reload-rules
  fi
  run udevadm trigger --subsystem-match=powercap --action=add
  info "energy_uj: root:$RAPL_GROUP 0440, other powercap files keep their modes"
}
