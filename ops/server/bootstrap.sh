#!/usr/bin/env bash
# One-time (and safe to re-run) setup of OMU's server, run by the OWNER as root on a fresh
# Ubuntu 24.04 server (docs/server-setup-checklist.txt, docs/server-migration-plan.md).
#
#   bootstrap.sh --ops-key /root/omu_ops.pub            first run
#   bootstrap.sh --ops-key /root/omu_ops.pub --lock-root after `ssh <SERVER_ADMIN_ALIAS>` works
#   bootstrap.sh --scripts-only                          re-install ops scripts after a review
#
# What it does, each step only if not already done:
#   - user "admin" (sudo, asks you for a sudo password once) with root's authorized SSH keys;
#     user "omu" (no sudo, no password) that runs OMU; lingering so its services run without
#     a login
#   - SSH: keys only, no password or keyboard-interactive login, AllowUsers admin omu; root login
#     stays key-only until --lock-root turns it off (so you can't lock yourself out)
#   - ufw: deny incoming, allow (rate-limited) SSH only
#   - unattended security updates, never an automatic reboot; a 2 GB swap file
#   - Docker (Ubuntu's docker.io + compose v2), git, the Postgres 16 client, Node 22, uv
#   - Postgres/Redis/Qdrant from a root-owned compose file (/etc/omu), loopback ports only,
#     started by the omu-infra system unit
#   - /srv/omu (omu's checkout, .env and data/), /usr/local/lib/omu (root-owned ops scripts)
#   - the omu_ops key from the file you give, as a forced command (ops.sh); nothing else may
#     log in as omu
#   - a read-only GitHub deploy key for omu (it prints the public half for you to add)
# No secret is in this script. It never prints a private key.
set -euo pipefail
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

NODE_VERSION="${NODE_VERSION:-22.20.0}"
UV_VERSION="${UV_VERSION:-0.12.23}"
LIB=/usr/local/lib/omu
OMU_HOME=/srv/omu
# GitHub's published SSH host key. Source, checked 2026-10-21 (D-080):
# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
# Published Ed25519 fingerprint: SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU
# (tests/test_static.sh recomputes it). If GitHub's key ever differs, the clone fails closed
# instead of trusting an unknown host.
GITHUB_HOST_KEY="github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

say() { printf '\n== %s\n' "$*"; }
die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

usage() { die "usage: bootstrap.sh --ops-key FILE [--lock-root] | --scripts-only"; }

check_system() {
  [[ "$(id -u)" -eq 0 ]] || die "run as root"
  # shellcheck disable=SC1091
  . /etc/os-release
  [[ "${ID:-}" == ubuntu ]] || die "written for Ubuntu (24.04 LTS); this is ${ID:-unknown}"
  [[ "${VERSION_ID:-}" == 24.04 ]] || say "note: tested against 24.04 only; this is $VERSION_ID"
}

valid_pubkey() {
  local f="$1"
  [[ -f "$f" ]] || die "no such file: $f"
  [[ "$(grep -cv '^\s*$' "$f")" -eq 1 ]] || die "$f must hold exactly one public key line"
  grep -Eq '^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]+( .*)?$' "$f" ||
    die "$f doesn't look like an SSH public key (a private key? never copy that)"
}

install_packages() {
  say "packages"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  # libatomic1: a shared library a Python wheel loads at run time; the cloud image lacks it (D-108).
  apt-get install -yq ca-certificates curl git ufw unattended-upgrades docker.io \
    docker-compose-v2 postgresql-client-16 xz-utils libatomic1
  systemctl enable --now docker
}

install_node() {
  if [[ -x /usr/local/bin/node && "$(/usr/local/bin/node --version)" == "v$NODE_VERSION" ]]; then
    return
  fi
  say "Node $NODE_VERSION"
  local base="https://nodejs.org/dist/v$NODE_VERSION" tarball="node-v$NODE_VERSION-linux-x64.tar.xz"
  local tmp
  tmp="$(mktemp -d)"
  curl -fsSLo "$tmp/$tarball" "$base/$tarball"
  curl -fsSLo "$tmp/SHASUMS256.txt" "$base/SHASUMS256.txt"
  (cd "$tmp" && grep " $tarball\$" SHASUMS256.txt | sha256sum -c --quiet) ||
    die "Node tarball checksum mismatch"
  mkdir -p /opt/node
  tar -xJf "$tmp/$tarball" -C /opt/node
  local d
  for d in node npm npx; do ln -sfn "/opt/node/node-v$NODE_VERSION-linux-x64/bin/$d" "/usr/local/bin/$d"; done
  rm -rf "$tmp"
}

create_users() {
  say "users"
  if ! id admin >/dev/null 2>&1; then
    adduser --disabled-password --gecos "" admin
    usermod -aG sudo admin
  fi
  if [[ -s /root/.ssh/authorized_keys ]]; then
    install -d -m 700 -o admin -g admin /home/admin/.ssh
    if ! cmp -s /root/.ssh/authorized_keys /home/admin/.ssh/authorized_keys; then
      install -m 600 -o admin -g admin /root/.ssh/authorized_keys /home/admin/.ssh/authorized_keys
    fi
  fi
  [[ -s /home/admin/.ssh/authorized_keys ]] ||
    die "admin has no SSH key (root's authorized_keys is empty?); add your key, then re-run"
  if passwd -S admin | awk '{exit ($2 == "P") ? 0 : 1}'; then
    :
  else
    say "set a password for admin (used only by sudo; SSH never accepts passwords)"
    passwd admin
  fi
  if ! id omu >/dev/null 2>&1; then
    adduser --disabled-password --gecos "" --shell /bin/sh omu
  fi
  usermod -s /bin/sh omu # dash: no BASH_ENV processing before the forced command
  loginctl enable-linger omu
}

harden_ssh() {
  local lock_root="$1" conf=/etc/ssh/sshd_config.d/10-omu.conf root_login=prohibit-password
  [[ "$lock_root" -eq 1 ]] && root_login=no
  say "ssh (root login: $root_login)"
  cat >"$conf.new" <<EOF
# Written by OMU's bootstrap.sh. Keys only; only admin and omu; omu runs ops.sh, nothing else.
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
PermitRootLogin $root_login
PermitUserEnvironment no
X11Forwarding no
AllowAgentForwarding no
AllowUsers admin omu$([[ "$lock_root" -eq 1 ]] || echo " root")

Match User omu
    ForceCommand $LIB/ops.sh
    AllowTcpForwarding no
    PermitTTY no

Match User admin
    AllowTcpForwarding local
EOF
  mv "$conf.new" "$conf"
  sshd -t || die "sshd config test failed; $conf left in place for you to inspect"
  systemctl reload ssh
}

firewall() {
  say "firewall"
  ufw default deny incoming
  ufw default allow outgoing
  ufw limit 22/tcp
  ufw --force enable
}

updates_and_swap() {
  say "security updates, swap"
  cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
  cat >/etc/apt/apt.conf.d/52omu-unattended <<'EOF'
// OMU: never reboot automatically; a reboot stops a running song. ops.sh status says when
// a reboot is required.
Unattended-Upgrade::Automatic-Reboot "false";
EOF
  if ! swapon --show | grep -q /swapfile; then
    [[ -f /swapfile ]] || fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
    swapon /swapfile
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
  fi
}

install_scripts() {
  say "ops scripts -> $LIB (root-owned: pushed code can't change them)"
  install -d -m 755 "$LIB" "$LIB/units"
  local f
  for f in lib.sh ops.sh services.sh deploy.sh backup.sh restore.sh prune-backups.sh; do
    install -m 755 "$HERE/$f" "$LIB/$f"
  done
  install -m 644 "$HERE"/units/* "$LIB/units/"
  printf 'OMU_HOME=%s\nOMU_USER_HOME=/home/omu\n' "$OMU_HOME" >"$LIB/ops.conf"
  chmod 644 "$LIB/ops.conf"
}

infra() {
  say "Postgres, Redis, Qdrant (loopback only)"
  install -d -m 755 /etc/omu
  # The same images and loopback ports as the repo's docker-compose.yml (a test checks it).
  cat >/etc/omu/docker-compose.yml <<'EOF'
name: omu
services:
  postgres:
    image: postgres:16-alpine
    environment: { POSTGRES_USER: omu, POSTGRES_PASSWORD: omu, POSTGRES_DB: omu }
    ports: ["127.0.0.1:5433:5432", "[::1]:5433:5432"]
    volumes: [pgdata:/var/lib/postgresql/data]
    restart: unless-stopped
  redis:
    image: redis:7-alpine
    ports: ["127.0.0.1:6380:6379", "[::1]:6380:6379"]
    volumes: [redisdata:/data]
    restart: unless-stopped
  qdrant:
    image: qdrant/qdrant:v1.12.4
    ports: ["127.0.0.1:6333:6333", "[::1]:6333:6333"]
    volumes: [qdrantdata:/qdrant/storage]
    restart: unless-stopped
volumes: { pgdata: {}, redisdata: {}, qdrantdata: {} }
EOF
  cat >/etc/systemd/system/omu-infra.service <<'EOF'
[Unit]
Description=OMU infrastructure (Postgres, Redis, Qdrant in Docker, loopback only)
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/etc/omu
ExecStart=/usr/bin/docker compose -f /etc/omu/docker-compose.yml up -d --wait
ExecStop=/usr/bin/docker compose -f /etc/omu/docker-compose.yml stop

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now omu-infra.service
}

omu_home() {
  say "$OMU_HOME and omu's keys"
  install -d -m 750 -o omu -g omu "$OMU_HOME" "$OMU_HOME/data"
  install -d -m 700 -o omu -g omu /home/omu/.ssh
  # Postgres on loopback; the password is the dev one in docker-compose.yml, not a secret.
  printf '127.0.0.1:5433:*:omu:omu\n' >/home/omu/.pgpass
  chown omu:omu /home/omu/.pgpass && chmod 600 /home/omu/.pgpass
  printf '%s\n' "$GITHUB_HOST_KEY" >/home/omu/.ssh/known_hosts
  cat >/home/omu/.ssh/config <<'EOF'
Host github.com
    IdentityFile ~/.ssh/github_deploy
    IdentitiesOnly yes
    StrictHostKeyChecking yes
EOF
  chown omu:omu /home/omu/.ssh/known_hosts /home/omu/.ssh/config
  chmod 600 /home/omu/.ssh/config
  if [[ ! -f /home/omu/.ssh/github_deploy ]]; then
    sudo -u omu ssh-keygen -q -t ed25519 -N "" -C "omu-server-deploy (read-only)" \
      -f /home/omu/.ssh/github_deploy
  fi
  if [[ ! -x /home/omu/.local/bin/uv ]]; then
    sudo -iu omu sh -c "curl -LsSf https://astral.sh/uv/$UV_VERSION/install.sh | sh"
  fi
}

install_ops_key() {
  local key_file="$1" line
  say "omu_ops key (forced command $LIB/ops.sh)"
  valid_pubkey "$key_file"
  line="restrict,command=\"$LIB/ops.sh\" $(tr -d '\r\n' <"$key_file")"
  printf '%s\n' "$line" >/home/omu/.ssh/authorized_keys.new
  chown omu:omu /home/omu/.ssh/authorized_keys.new
  chmod 600 /home/omu/.ssh/authorized_keys.new
  mv /home/omu/.ssh/authorized_keys.new /home/omu/.ssh/authorized_keys
}

main() {
  local ops_key="" lock_root=0 scripts_only=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --ops-key) ops_key="${2:-}" && shift 2 ;;
      --lock-root) lock_root=1 && shift ;;
      --scripts-only) scripts_only=1 && shift ;;
      *) usage ;;
    esac
  done
  check_system
  if [[ $scripts_only -eq 1 ]]; then
    install_scripts
    return 0
  fi
  [[ -n "$ops_key" ]] || usage
  valid_pubkey "$ops_key"
  install_packages
  install_node
  create_users
  install_scripts
  omu_home
  install_ops_key "$ops_key"
  harden_ssh "$lock_root"
  firewall
  updates_and_swap
  infra
  say "done"
  echo "Add this READ-ONLY deploy key on GitHub (repo Settings > Deploy keys, write access OFF):"
  cat /home/omu/.ssh/github_deploy.pub
  if [[ $lock_root -eq 0 ]]; then
    echo "Next: in a NEW PowerShell window check 'ssh <SERVER_ADMIN_ALIAS>' works, then re-run with --lock-root."
  fi
}
main "$@"
exit $?
