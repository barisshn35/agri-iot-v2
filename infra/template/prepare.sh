#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA="$(cd "$HERE/.." && pwd)"

NTP_SERVER=""
ADMIN_USER="${SUDO_USER:-}"
SSH_PUBKEY_FILE=""
MGMT_CIDR=""
NODE_EXPORTER_VERSION="1.9.1"
TEXTFILE_DIR=/var/lib/node_exporter/textfile_collector
DOCKER_DAEMON_JSON="${AGRI_DOCKER_DAEMON_JSON:-/etc/docker/daemon.json}"
VSENSORS_DIR=/var/lib/agri-iot/vsensors
SERVICE_UID=10001
DRY_RUN=0
SEAL=0
FORCE=0

usage() {
  cat >&2 <<'USAGE'
usage: prepare.sh --ntp-server IP --mgmt-cidr CIDR [--admin-user NAME] [--ssh-pubkey-file FILE]
                  [--node-exporter-version V] [--seal] [--force] [--dry-run]
USAGE
}

need_value() { [ $# -ge 2 ] && [ -n "$2" ] || { echo "error: $1 needs a value" >&2; exit 2; }; }

while [ $# -gt 0 ]; do
  case "$1" in
    --ntp-server) need_value "$@"; NTP_SERVER="$2"; shift 2 ;;
    --admin-user) need_value "$@"; ADMIN_USER="$2"; shift 2 ;;
    --ssh-pubkey-file) need_value "$@"; SSH_PUBKEY_FILE="$2"; shift 2 ;;
    --mgmt-cidr) need_value "$@"; MGMT_CIDR="$2"; shift 2 ;;
    --node-exporter-version) need_value "$@"; NODE_EXPORTER_VERSION="$2"; shift 2 ;;
    --seal) SEAL=1; shift ;;
    --force) FORCE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done

[[ "$NTP_SERVER" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "error: --ntp-server is required, an IPv4 address" >&2; exit 2; }
[[ "$MGMT_CIDR" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$ ]] || { echo "error: --mgmt-cidr is required, a CIDR" >&2; exit 2; }
[[ "$NODE_EXPORTER_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "error: bad --node-exporter-version" >&2; exit 2; }
if [ -n "$SSH_PUBKEY_FILE" ] && [ ! -f "$SSH_PUBKEY_FILE" ]; then
  echo "error: $SSH_PUBKEY_FILE not found" >&2
  exit 2
fi

step() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '    [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

install_file() {
  local source_file="$1" target="$2" mode="$3"
  if [ -f "$target" ] && cmp -s "$source_file" "$target"; then
    info "unchanged: $target"
    return 1
  fi
  info "writing: $target"
  run install -D -m "$mode" "$source_file" "$target"
  return 0
}

if [ "$DRY_RUN" -eq 0 ] && [ "$EUID" -ne 0 ]; then
  echo "error: run as root or use --dry-run" >&2
  exit 1
fi
if [ -r /etc/os-release ]; then
  . /etc/os-release
  [ "${ID:-}" = "ubuntu" ] || echo "warning: tested on Ubuntu only, found ${ID:-unknown}"
fi
CODENAME="${VERSION_CODENAME:-noble}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

step "1/9 Base packages"
PACKAGES=(ca-certificates curl gnupg chrony ufw iperf3 python3 python3-yaml jq tcpdump iproute2 openssh-server make git)
MISSING=()
for package in "${PACKAGES[@]}"; do
  dpkg -s "$package" >/dev/null 2>&1 || MISSING+=("$package")
done
if [ "${#MISSING[@]}" -eq 0 ]; then
  info "all present"
else
  info "installing: ${MISSING[*]}"
  run apt-get update -q
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${MISSING[@]}"
fi

step "2/9 Time zone UTC"
ZONE="$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || true)"
if [ "$ZONE" = "UTC" ] || [ "$ZONE" = "Etc/UTC" ]; then
  info "already UTC"
else
  run timedatectl set-timezone UTC
fi

step "3/9 Docker Engine and compose plugin"
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  info "present: $(docker --version 2>/dev/null)"
else
  KEYRING=/etc/apt/keyrings/docker.asc
  if [ ! -s "$KEYRING" ]; then
    run install -m 0755 -d /etc/apt/keyrings
    run curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$KEYRING"
    run chmod a+r "$KEYRING"
  fi
  echo "deb [arch=$(dpkg --print-architecture 2>/dev/null || echo amd64) signed-by=$KEYRING] https://download.docker.com/linux/ubuntu $CODENAME stable" > "$WORK/docker.list"
  install_file "$WORK/docker.list" /etc/apt/sources.list.d/docker.list 0644 || true
  run apt-get update -q
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
run systemctl enable --now docker
if [ -n "$ADMIN_USER" ] && id "$ADMIN_USER" >/dev/null 2>&1; then
  if id -nG "$ADMIN_USER" | tr ' ' '\n' | grep -qx docker; then
    info "$ADMIN_USER already in group docker"
  else
    run usermod -aG docker "$ADMIN_USER"
  fi
fi
DAEMON_ARGS=(--path "$DOCKER_DAEMON_JSON")
[ "$DRY_RUN" -eq 0 ] || DAEMON_ARGS+=(--dry-run)
DAEMON_RESULT="$(PYTHONPATH="$INFRA" "${PYTHON:-python3}" -m agri_infra.docker_daemon "${DAEMON_ARGS[@]}")"
printf '%s\n' "$DAEMON_RESULT" | sed 's/^/    /'
if printf '%s\n' "$DAEMON_RESULT" | grep -q '^writing:'; then
  if [ "$DRY_RUN" -eq 1 ] || systemctl is-active --quiet docker; then
    run systemctl restart docker
    info "image store is now overlay2: images built under the containerd store are not listed any more, build them again"
  else
    info "docker is not running, the setting applies when it starts"
  fi
fi

step "4/9 chrony client, server $NTP_SERVER"
CHRONY_ARGS=(client --server "$NTP_SERVER")
[ "$DRY_RUN" -eq 0 ] || CHRONY_ARGS+=(--dry-run)
bash "$INFRA/chrony/setup.sh" "${CHRONY_ARGS[@]}"

step "5/9 node_exporter $NODE_EXPORTER_VERSION"
BINARY=/usr/local/bin/node_exporter
if [ -x "$BINARY" ] && "$BINARY" --version 2>&1 | grep -q "version $NODE_EXPORTER_VERSION "; then
  info "present: $BINARY"
else
  ARCH="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
  NAME="node_exporter-${NODE_EXPORTER_VERSION}.linux-${ARCH}"
  BASE="https://github.com/prometheus/node_exporter/releases/download/v${NODE_EXPORTER_VERSION}"
  run curl -fsSL -o "$WORK/$NAME.tar.gz" "$BASE/$NAME.tar.gz"
  run curl -fsSL -o "$WORK/sha256sums.txt" "$BASE/sha256sums.txt"
  if [ "$DRY_RUN" -eq 0 ]; then
    (cd "$WORK" && grep " $NAME.tar.gz\$" sha256sums.txt | sha256sum -c -) || { echo "error: node_exporter checksum mismatch" >&2; exit 1; }
    tar -xzf "$WORK/$NAME.tar.gz" -C "$WORK"
  fi
  run install -m 0755 "$WORK/$NAME/node_exporter" "$BINARY"
fi
if id node_exporter >/dev/null 2>&1; then
  info "user node_exporter exists"
else
  run useradd --system --no-create-home --shell /usr/sbin/nologin node_exporter
fi
if [ -d "$TEXTFILE_DIR" ]; then
  info "keeping $TEXTFILE_DIR as it is, textfile-writer.sh may have opened it for a writer"
else
  run install -d -m 0755 -o root -g node_exporter "$TEXTFILE_DIR"
fi
if install_file "$HERE/node_exporter.service" /etc/systemd/system/node_exporter.service 0644; then
  run systemctl daemon-reload
  run systemctl restart node_exporter
fi
run systemctl enable --now node_exporter

step "6/9 Data directory for vsensors, labels.csv"
run install -d -m 0755 -o "$SERVICE_UID" -g "$SERVICE_UID" "$VSENSORS_DIR"
run install -d -m 0755 /etc/agri-iot

step "7/9 SSH: key only"
HAVE_KEYS=0
if [ -n "$ADMIN_USER" ] && id "$ADMIN_USER" >/dev/null 2>&1; then
  HOME_DIR="$(getent passwd "$ADMIN_USER" 2>/dev/null | cut -d: -f6 || true)"
  AUTHORIZED="$HOME_DIR/.ssh/authorized_keys"
  if [ -n "$SSH_PUBKEY_FILE" ]; then
    KEY="$(cat "$SSH_PUBKEY_FILE")"
    if [ -f "$AUTHORIZED" ] && grep -qxF "$KEY" "$AUTHORIZED"; then
      info "key already in $AUTHORIZED"
    else
      run install -d -m 0700 -o "$ADMIN_USER" -g "$ADMIN_USER" "$HOME_DIR/.ssh"
      if [ "$DRY_RUN" -eq 0 ]; then
        printf '%s\n' "$KEY" >> "$AUTHORIZED"
        chown "$ADMIN_USER:$ADMIN_USER" "$AUTHORIZED"
        chmod 0600 "$AUTHORIZED"
      fi
    fi
  fi
  [ ! -s "$AUTHORIZED" ] || HAVE_KEYS=1
fi
if [ "$HAVE_KEYS" -eq 0 ] && [ "$FORCE" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then
  echo "error: no authorized_keys for '${ADMIN_USER:-?}', refusing to disable password login; pass --ssh-pubkey-file or --force" >&2
  exit 1
fi
if install_file "$HERE/sshd-hardening.conf" /etc/ssh/sshd_config.d/10-agri-iot.conf 0644; then
  run sshd -t
  run systemctl reload ssh
fi

step "8/9 ufw: default deny, SSH from mgmt-net until firewall-role.sh runs"
run ufw default deny incoming
run ufw default allow outgoing
run ufw default deny routed
run ufw allow from "$MGMT_CIDR" to any port 22 proto tcp comment agri-template-ssh
if ufw status 2>/dev/null | grep -q "Status: active"; then
  info "ufw already active"
else
  run ufw --force enable
fi

step "9/9 Seal for cloning"
if [ "$SEAL" -eq 1 ]; then
  install_file "$HERE/regen-ssh-host-keys.service" /etc/systemd/system/regen-ssh-host-keys.service 0644 || true
  run systemctl daemon-reload
  run systemctl enable regen-ssh-host-keys.service
  run find /etc/ssh -maxdepth 1 -name 'ssh_host_*' -type f -delete
  run truncate -s 0 /etc/machine-id
  run rm -f /var/lib/dbus/machine-id
  run ln -sf /etc/machine-id /var/lib/dbus/machine-id
  run apt-get clean
  info "sealed, shut down now and add the VM to the catalog"
else
  info "skipped, use --seal on the last run before templating"
fi

step "done"
[ "$DRY_RUN" -eq 0 ] || info "dry-run: nothing was changed"
exit 0
