#!/usr/bin/env bash
# backup.sh and restore.sh against a real, throwaway Postgres database: back up a small
# database plus a storage folder, restore both under new names, compare; a changed file and an
# existing or live target are refused. Needs pg_dump/psql and a server (PGHOST etc.); skipped
# when there is none, unless OMU_REQUIRE_PG=1 (CI).
set -euo pipefail
# shellcheck source=helpers.sh
. "$(dirname "${BASH_SOURCE[0]}")/helpers.sh"

export PGHOST="${PGHOST:-127.0.0.1}" PGPORT="${PGPORT:-5432}" PGUSER="${PGUSER:-omu}"
if ! command -v pg_dump >/dev/null 2>&1 || ! pg_isready -q 2>/dev/null; then
  if [[ "${OMU_REQUIRE_PG:-0}" == 1 ]]; then
    echo "test_backup_restore.sh: Postgres required but not reachable" >&2
    exit 1
  fi
  echo "test_backup_restore.sh: skipped (no Postgres client or server here)"
  exit 0
fi

T="$(new_tmp)"
SUFFIX="$$_$RANDOM"
SRC="omu_bk_src_$SUFFIX"
DST="omu_bk_dst_$SUFFIX"
cleanup() {
  # Only the throwaway databases this test created.
  dropdb --if-exists "$SRC" 2>/dev/null || true
  dropdb --if-exists "$DST" 2>/dev/null || true
  rm -rf "$T"
}
trap cleanup EXIT

createdb "$SRC"
psql -q -d "$SRC" -v ON_ERROR_STOP=1 <<'SQL'
CREATE TABLE songs (id serial PRIMARY KEY, title text NOT NULL);
INSERT INTO songs (title) VALUES ('sample song'), ('second'), ('third');
SQL
# The real layout: ws/<workspace>/<kind>/<asset>.<ext>, one file of every asset kind (D-101).
KINDS="reference_upload sample_upload voice_clip candidate_audio stem mix master lora_weights preview hum_upload voice_take"
for kind in $KINDS; do
  mkdir -p "$T/data/storage/ws/w1/$kind"
  printf '%s bytes' "$kind" >"$T/data/storage/ws/w1/$kind/a1.bin"
done
mkdir -p "$T/data/gpu-spool/job1"
printf 'paid GPU output' >"$T/data/gpu-spool/job1/take.flac"
export OMU_HOME="$T" OMU_DATA="$T/data" OMU_BACKUP_DIR="$T/data/backups" OMU_BACKUP_MIN_FREE_GB=0

OMU_DB="$SRC" "$SERVER_DIR/backup.sh" --storage >"$T/out" 2>&1
dump="$(find "$T/data/backups" -name 'omu-*.dump')"
archive="$(find "$T/data/backups" -name 'storage-*.tar.gz')"
spool="$(find "$T/data/backups" -name 'spool-*.tar.gz')"
check "a spool archive was written (GPU downloads still unproven as stored)" test -s "$spool" -a -s "$spool.sha256"
for kind in $KINDS; do
  check "the storage archive has $kind" tar -tzf "$archive" "storage/ws/w1/$kind/a1.bin"
done
check "a dump was written" test -s "$dump"
check "a storage archive was written" test -s "$archive"
check "each has a .sha256" test -s "$dump.sha256" -a -s "$archive.sha256"
check "no partial files left" test -z "$(find "$T/data/backups" -name '*.partial')"

set +e
OMU_DB=omu "$SERVER_DIR/restore.sh" --dump "$dump" --db "$DST" --storage "$archive" --spool "$spool" >"$T/out" 2>&1
rc=$?
set -e
check "restore succeeds" test "$rc" -eq 0
check "rows match" test "$(psql -tA -d "$DST" -c 'SELECT count(*) FROM songs')" = 3
check "content matches" test "$(psql -tA -d "$DST" -c 'SELECT title FROM songs ORDER BY id LIMIT 1')" = "sample song"
restored="$(find "$T/data" -maxdepth 1 -type d -name 'storage.restored-*')"
check "storage restored beside the live one" test -n "$restored"
check "storage files match" diff -r "$T/data/storage" "$restored"
spool_restored="$(find "$T/data" -maxdepth 1 -type d -name 'gpu-spool.restored-*')"
check "spool restored beside the live one, never over it" diff -r "$T/data/gpu-spool" "$spool_restored"

set +e
OMU_DB=omu "$SERVER_DIR/restore.sh" --dump "$dump" --db "$DST" >"$T/out" 2>&1
rc=$?
set -e
check "an existing target is refused" test "$rc" -ne 0
check "  ...with a reason" grep -q "already exists" "$T/out"

set +e
OMU_DB="$SRC" "$SERVER_DIR/restore.sh" --dump "$dump" --db "$SRC" </dev/null >"$T/out" 2>&1
rc=$?
set -e
check "the live database needs --replace-live" grep -q "add --replace-live" "$T/out"
check "  ...and is refused without it" test "$rc" -ne 0

printf 'x' >>"$dump"
set +e
OMU_DB=omu "$SERVER_DIR/restore.sh" --dump "$dump" --db "${DST}_2" >"$T/out" 2>&1
rc=$?
set -e
check "a changed dump is refused" test "$rc" -ne 0
check "  ...before any database is created" test -z "$(psql -tA -d postgres -c "SELECT 1 FROM pg_database WHERE datname = '${DST}_2'")"
check "the source is untouched" test "$(psql -tA -d "$SRC" -c 'SELECT count(*) FROM songs')" = 3

finish
