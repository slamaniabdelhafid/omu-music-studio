#!/usr/bin/env bash
# List backups older than the newest N (default 14) of each kind. Dry run by default: it only
# prints. With --apply it asks on the terminal and deletes only after you type "delete".
#   prune-backups.sh [--keep N] [--apply]
set -euo pipefail
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

main() {
  local keep=14 apply=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --keep) keep="${2:-}" && shift 2 ;;
      --apply) apply=1 && shift ;;
      *) die "usage: prune-backups.sh [--keep N] [--apply]" ;;
    esac
  done
  [[ "$keep" =~ ^[0-9]+$ && "$keep" -ge 1 ]] || die "--keep needs a number >= 1"
  local old=() kind f
  for kind in 'omu-*.dump' 'storage-*.tar.gz' 'spool-*.tar.gz'; do
    while IFS= read -r f; do old+=("$f"); done < <(
      find "$OMU_BACKUP_DIR" -maxdepth 1 -name "$kind" 2>/dev/null | sort -r | tail -n +"$((keep + 1))"
    )
  done
  if [[ ${#old[@]} -eq 0 ]]; then
    echo "nothing older than the newest $keep of each kind"
    return 0
  fi
  printf 'older than the newest %s of each kind:\n' "$keep"
  printf '  %s\n' "${old[@]}"
  if [[ $apply -eq 0 ]]; then
    echo "dry run: nothing deleted (add --apply to be asked)"
    return 0
  fi
  local answer=""
  { exec 3</dev/tty; } 2>/dev/null || die "--apply needs a terminal to confirm"
  printf 'Type "delete" to remove these %s files and their .sha256: ' "${#old[@]}" >/dev/tty
  read -r answer <&3 || true
  [[ "$answer" == delete ]] || die "not confirmed; nothing deleted"
  for f in "${old[@]}"; do rm -f -- "$f" "$f.sha256"; done
  echo "deleted ${#old[@]} files"
}
main "$@"
exit $?
