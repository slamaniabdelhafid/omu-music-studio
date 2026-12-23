#!/usr/bin/env bash
# Restore a backup made by backup.sh (or by the PC's pg_dump, with a .sha256 beside it).
#   restore.sh --dump FILE --db NAME [--storage FILE] [--spool FILE]
#   restore.sh --dump FILE --db omu --replace-live [--storage FILE]
#
# - Every file is checked against its .sha256 first; a mismatch stops before anything changes.
# - A new database NAME must not exist yet; it is created and restored into.
# - The live database (omu) is replaced only with --replace-live and a typed confirmation on
#   the terminal. The old one is renamed to <name>_before_<UTC time>, never dropped. Stop the
#   services first (ssh <SERVER_OPS_ALIAS> cannot do this: it is an admin step).
# - A storage archive is unpacked into data/storage.restored-<UTC time>; with --replace-live the
#   current data/storage is moved to data/storage.before-<UTC time> and the restored one takes
#   its place. Nothing is deleted.
# - A spool archive (backup.sh --storage, D-101) is unpacked into data/gpu-spool.restored-<UTC time>,
#   never over the live spool: those copies are checked and moved by hand.
set -euo pipefail
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

usage() { die "usage: restore.sh --dump FILE --db NAME [--storage FILE] [--spool FILE] [--replace-live]"; }

db_exists() {
  [[ "$(psql -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$1'")" == 1 ]]
}

confirm_on_terminal() {
  local expected="$1" answer=""
  if ! { exec 3</dev/tty; } 2>/dev/null; then
    die "--replace-live needs a terminal to confirm; refusing"
  fi
  printf 'This replaces the live database %s. Type its name to continue: ' "$expected" >/dev/tty
  read -r answer <&3 || true
  exec 3<&-
  [[ "$answer" == "$expected" ]] || die "not confirmed; nothing changed"
}

main() {
  local dump="" db="" storage="" spool="" replace_live=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --dump) dump="${2:-}" && shift 2 ;;
      --db) db="${2:-}" && shift 2 ;;
      --storage) storage="${2:-}" && shift 2 ;;
      --spool) spool="${2:-}" && shift 2 ;;
      --replace-live) replace_live=1 && shift ;;
      *) usage ;;
    esac
  done
  [[ -n "$dump" && -n "$db" ]] || usage
  [[ "$db" =~ ^[a-z_][a-z0-9_]{0,62}$ ]] || die "database name must be lowercase letters, digits, _"
  check_sha256 "$dump"
  if [[ -n "$storage" ]]; then check_sha256 "$storage"; fi
  if [[ -n "$spool" ]]; then check_sha256 "$spool"; fi
  log "checksums match"

  local ts
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  if [[ "$db" == "$OMU_DB" ]]; then
    [[ $replace_live -eq 1 ]] || die "$db is the live database: add --replace-live to replace it"
    confirm_on_terminal "$db"
    if db_exists "$db"; then
      psql -d postgres -v ON_ERROR_STOP=1 -qc "ALTER DATABASE \"$db\" RENAME TO \"${db}_before_$ts\"" ||
        die "could not rename $db (are the services stopped?)"
      log "kept the old database as ${db}_before_$ts"
    fi
  elif db_exists "$db"; then
    die "database $db already exists; choose a new name (nothing changed)"
  fi
  local pg_restore_bin
  pg_restore_bin="$(pg_tool pg_restore)" || exit 1 # before anything is created (D-124)
  createdb "$db"
  "$pg_restore_bin" --no-owner --exit-on-error -d "$db" "$dump" || die "pg_restore into $db failed"
  log "restored $(basename "$dump") into $db"

  if [[ -n "$storage" ]]; then
    local target="$OMU_DATA/storage.restored-$ts"
    mkdir -p "$target"
    tar -xzf "$storage" -C "$target" --strip-components=1
    log "storage unpacked into $target ($(find "$target" -type f | wc -l | tr -d ' ') files)"
    if [[ $replace_live -eq 1 ]]; then
      if [[ -d "$OMU_DATA/storage" ]]; then mv "$OMU_DATA/storage" "$OMU_DATA/storage.before-$ts"; fi
      mv "$target" "$OMU_DATA/storage"
      log "data/storage replaced; the previous one is data/storage.before-$ts"
    fi
  fi
  if [[ -n "$spool" ]]; then
    local spool_target="$OMU_DATA/gpu-spool.restored-$ts"
    mkdir -p "$spool_target"
    tar -xzf "$spool" -C "$spool_target" --strip-components=1
    log "gpu-spool unpacked into $spool_target ($(find "$spool_target" -type f | wc -l | tr -d ' ') files); move what you need by hand"
  fi
}
main "$@"
exit $?
