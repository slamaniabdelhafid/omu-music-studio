#!/usr/bin/env bash
# Back up OMU's database, and with --storage also data/storage (docs/server-migration-plan.md §7).
#   backup.sh             pg_dump -Fc of the database  -> data/backups/omu-<UTC time>.dump
#   backup.sh --storage   ... plus a tar.gz of storage -> data/backups/storage-<UTC time>.tar.gz
#                         and, if data/gpu-spool holds anything, of it -> spool-<UTC time>.tar.gz
# data/storage holds every stored file, by kind under ws/<workspace>/<kind>/ (takes, stems, mixes,
# masters, previews, uploads, hum ideas, voice takes); snapshots, ideas, takes and spend records
# are database rows, so the dump has them. The spool keeps GPU downloads still unproven as stored:
# such a copy may be the only one of paid GPU work (D-060, D-101).
# Each file gets a .sha256 beside it. Files are written under a temporary name and renamed when
# complete. Nothing is ever deleted here; prune-backups.sh lists old ones and asks first.
set -euo pipefail
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

MIN_FREE_GB="${OMU_BACKUP_MIN_FREE_GB:-5}"

free_kb() { df -Pk "$1" | awk 'NR==2 {print $4}'; }

main() {
  local with_storage=0
  case "${1:-}" in
    "") ;;
    --storage) with_storage=1 ;;
    *) die "usage: backup.sh [--storage]" ;;
  esac
  [[ $# -le 1 ]] || die "usage: backup.sh [--storage]"
  mkdir -p "$OMU_BACKUP_DIR"
  local ts dump
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  dump="$OMU_BACKUP_DIR/omu-$ts.dump"
  local pg_dump_bin pg_restore_bin
  pg_dump_bin="$(pg_tool pg_dump)" || exit 1
  pg_restore_bin="$(pg_tool pg_restore)" || exit 1
  "$pg_dump_bin" -Fc --no-owner -d "$OMU_DB" -f "$dump.partial" || {
    rm -f "$dump.partial"
    die "pg_dump of $OMU_DB failed"
  }
  # A dump that the matching pg_restore can't even list is not a backup (D-124).
  "$pg_restore_bin" --list "$dump.partial" >/dev/null || {
    rm -f "$dump.partial"
    die "the dump of $OMU_DB is unreadable; no backup was written"
  }
  mv "$dump.partial" "$dump"
  write_sha256 "$dump"
  log "database $OMU_DB -> $dump ($(du -h "$dump" | cut -f1))"

  if [[ $with_storage -eq 1 ]]; then
    local storage="$OMU_DATA/storage" archive need_kb
    archive="$OMU_BACKUP_DIR/storage-$ts.tar.gz"
    if [[ ! -d "$storage" ]]; then
      log "no storage folder at $storage; nothing to archive"
    else
      need_kb=$(($(du -sk "$storage" | cut -f1) + MIN_FREE_GB * 1024 * 1024))
      [[ "$(free_kb "$OMU_BACKUP_DIR")" -gt "$need_kb" ]] ||
        die "not enough free disk for a storage archive (keeps ${MIN_FREE_GB} GB free)"
      tar -czf "$archive.partial" -C "$OMU_DATA" storage
      mv "$archive.partial" "$archive"
      write_sha256 "$archive"
      log "storage -> $archive ($(du -h "$archive" | cut -f1))"
    fi
    local spool="$OMU_DATA/gpu-spool" spool_archive
    if [[ -d "$spool" && -n "$(find "$spool" -type f -print -quit)" ]]; then
      spool_archive="$OMU_BACKUP_DIR/spool-$ts.tar.gz"
      tar -czf "$spool_archive.partial" -C "$OMU_DATA" gpu-spool
      mv "$spool_archive.partial" "$spool_archive"
      write_sha256 "$spool_archive"
      log "gpu-spool -> $spool_archive ($(du -h "$spool_archive" | cut -f1))"
    fi
  fi
  echo "$dump"
}
main "$@"
exit $?
