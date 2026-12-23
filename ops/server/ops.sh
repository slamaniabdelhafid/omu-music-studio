#!/bin/bash -p
# OMU's forced command for the omu_ops key (docs/server-migration-plan.md §4, D-070).
# In /home/omu/.ssh/authorized_keys (written by bootstrap.sh):
#   restrict,command="/usr/local/lib/omu/ops.sh" ssh-ed25519 AAAA... omu_ops
#
# The verb the client asks for arrives in SSH_ORIGINAL_COMMAND. Accepted, exactly one of:
#   status | deploy | backup-now | logs <api|worker|web> | restart <api|worker|web>
# Anything else is refused and logged. The script first re-runs itself with an empty
# environment, so no variable the client sends is used; its only settings come from ops.conf
# beside it, which bootstrap.sh writes as root. It takes no arguments of its own.
# bash -p (privileged mode) ignores BASH_ENV, ENV and functions exported in the environment, so
# not even the first pass before the re-run reads anything the client could set. omu's login
# shell is /bin/sh (dash), which doesn't read BASH_ENV either.
set -euo pipefail

CLEAN_PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
PATH="$CLEAN_PATH" # before any command runs, even in the first pass
export PATH
SELF="$(readlink -f "${BASH_SOURCE[0]}")"
HERE="$(dirname "$SELF")"
SENTINEL=--clean-environment

if [[ $# -eq 0 ]]; then
  # Only SSH_ORIGINAL_COMMAND (sshd sets it: the input to validate) crosses over.
  exec env -i PATH="$CLEAN_PATH" LANG=C.UTF-8 \
    SSH_ORIGINAL_COMMAND="${SSH_ORIGINAL_COMMAND-}" "$SELF" "$SENTINEL"
fi
if [[ $# -ne 1 || "$1" != "$SENTINEL" ]]; then
  echo "refused: ops.sh takes no arguments" >&2
  exit 64
fi

# Settings: KEY=VALUE lines from ops.conf (root-owned), only these keys.
OMU_HOME=/srv/omu
OMU_USER_HOME=/home/omu
OMU_TOOLS_DIR=""  # tests only: a folder of stand-in commands put first on PATH
if [[ -f "$HERE/ops.conf" ]]; then
  while IFS='=' read -r key value; do
    case "$key" in
      OMU_HOME) OMU_HOME="$value" ;;
      OMU_USER_HOME) OMU_USER_HOME="$value" ;;
      OMU_TOOLS_DIR) OMU_TOOLS_DIR="$value" ;;
      "" | \#*) ;;
      *) echo "refused: unknown key in ops.conf" >&2 && exit 70 ;;
    esac
  done <"$HERE/ops.conf"
fi
export HOME="$OMU_USER_HOME" OMU_HOME
XDG_RUNTIME_DIR="/run/user/$(id -u)"
export XDG_RUNTIME_DIR
if [[ -n "$OMU_TOOLS_DIR" ]]; then PATH="$OMU_TOOLS_DIR:$PATH"; fi
export PATH

LOG_FILE="$OMU_HOME/data/logs/ops.log"
record() {
  local line
  line="$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
  if mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null; then
    printf '%s\n' "$line" >>"$LOG_FILE" || true
  fi
  if command -v logger >/dev/null 2>&1; then logger -t omu-ops -- "$*" || true; fi
}

request="${SSH_ORIGINAL_COMMAND-}"
shown="$(printf '%q' "${request:0:200}")"
if [[ ${#request} -gt 64 ||
  ! "$request" =~ ^(status|deploy|backup-now|(logs|restart)\ (api|worker|web))$ ]]; then
  record "refused request=$shown"
  echo "refused: allowed are status, deploy, backup-now, logs <api|worker|web>," \
    "restart <api|worker|web>" >&2
  exit 64
fi

record "accepted request=$shown"
read -r verb unit <<<"$request"
case "$verb" in
  status) exec "$HERE/services.sh" status ;;
  deploy) exec "$HERE/deploy.sh" ;;
  backup-now) exec "$HERE/backup.sh" --storage ;;
  logs) exec journalctl --user -u "omu-$unit.service" -n 200 --no-pager -o short-iso ;;
  restart)
    systemctl --user restart "omu-$unit.service"
    exec systemctl --user is-active "omu-$unit.service"
    ;;
esac
echo "refused: unreachable" >&2
exit 70
