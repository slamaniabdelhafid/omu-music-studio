#!/usr/bin/env bash
# The omu user's systemd user services (docs/server-migration-plan.md §2).
#   services.sh install          copy the unit files, reload, enable (idempotent)
#   services.sh restart [unit]   restart api, worker, web, or all three
#   services.sh status           units, commit, disk, memory, last backup, reboot flag
set -euo pipefail
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

UNIT_DIR="${OMU_UNIT_DIR:-$HOME/.config/systemd/user}"

install_units() {
  mkdir -p "$UNIT_DIR"
  local f changed=0
  for f in "$HERE"/units/*.service "$HERE"/units/*.timer; do
    if ! cmp -s "$f" "$UNIT_DIR/$(basename "$f")"; then
      install -m 644 "$f" "$UNIT_DIR/$(basename "$f")"
      changed=1
    fi
  done
  if [[ $changed -eq 1 ]]; then user_systemctl daemon-reload; fi
  local u
  for u in "${OMU_UNITS[@]}"; do user_systemctl enable --quiet "omu-$u.service"; done
  user_systemctl enable --quiet --now omu-backup.timer
  log "units installed in $UNIT_DIR"
}

restart_units() {
  local target="${1:-all}" u
  if [[ "$target" == all ]]; then
    for u in "${OMU_UNITS[@]}"; do user_systemctl restart "omu-$u.service"; done
  else
    is_unit "$target" || die "unknown unit: $target"
    user_systemctl restart "omu-$target.service"
  fi
}

status() {
  local u
  echo "== services"
  for u in "${OMU_UNITS[@]}"; do
    printf '  omu-%-7s %s\n' "$u" "$(user_systemctl is-active "omu-$u.service" 2>/dev/null || true)"
  done
  echo "== code"
  if [[ -d "$OMU_HOME/.git" ]]; then
    echo "  $(git -C "$OMU_HOME" log -1 --format='%h %cs %s')"
  else
    echo "  no checkout yet (run deploy)"
  fi
  echo "== disk"
  df -h "$OMU_HOME" | sed 's/^/  /'
  echo "== memory"
  if command -v free >/dev/null 2>&1; then free -m | sed 's/^/  /'; fi
  echo "== last backup"
  local last
  last="$(find "$OMU_BACKUP_DIR" -maxdepth 1 -name 'omu-*.dump' 2>/dev/null | sort | tail -n 1)"
  echo "  ${last:-none}"
  if [[ -f /var/run/reboot-required ]]; then
    echo "== REBOOT REQUIRED (security updates); reboot when no song is running"
  fi
}

main() {
  case "${1:-}" in
    install) install_units ;;
    restart) restart_units "${2:-all}" ;;
    status) status ;;
    *) die "usage: services.sh install | restart [api|worker|web] | status" ;;
  esac
}
main "$@"
exit $?
