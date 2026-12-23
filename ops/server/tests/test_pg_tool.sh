#!/usr/bin/env bash
# The client tools backup.sh and restore.sh use must match the Postgres SERVER's major version
# (D-124): a newer pg_dump's archive doesn't restore into an older server. Fake psql/pg_dump/
# pg_restore stand in for Postgres, so this runs anywhere, with no database.
set -euo pipefail
# shellcheck source=helpers.sh
. "$(dirname "${BASH_SOURCE[0]}")/helpers.sh"

T="$(new_tmp)"
trap 'rm -rf "$T"' EXIT

# A fake client "$2" of major version "$3" in "$1": it says its version, and pg_dump writes a file.
fake() {
  mkdir -p "$1"
  cat >"$1/$2" <<EOF
#!/usr/bin/env bash
if [[ "\${1:-}" == --version ]]; then echo "$2 (PostgreSQL) $3.6"; exit 0; fi
if [[ "$2" == pg_dump ]]; then
  while [[ \$# -gt 0 ]]; do [[ "\$1" == -f ]] && printf 'PGDMP fake' >"\$2"; shift; done
fi
echo "$3" >>"$T/used"
exit 0
EOF
  chmod +x "$1/$2"
}
# psql answers like a Postgres 16 server.
mkdir -p "$T/path"
cat >"$T/path/psql" <<'EOF'
#!/usr/bin/env bash
echo 160015
EOF
chmod +x "$T/path/psql"
fake "$T/path" pg_dump 18
fake "$T/path" pg_restore 18
export PATH="$T/path:$PATH" OMU_HOME="$T" OMU_DATA="$T/data" OMU_BACKUP_DIR="$T/data/backups"

# 1. Only a newer client on PATH: backup.sh refuses, says what to install, writes nothing.
set +e
OMU_PG_LIBDIR="$T/none" "$SERVER_DIR/backup.sh" >"$T/out" 2>&1
rc=$?
set -e
check "a pg_dump newer than the server is refused" test "$rc" -ne 0
check "  ...saying which client to install" grep -q "postgresql-client-16" "$T/out"
check "  ...and no backup is written" test -z "$(find "$T/data/backups" -name 'omu-*.dump' 2>/dev/null)"

# 2. The matching client in /usr/lib/postgresql/16/bin is used, not the newer one on PATH.
fake "$T/lib/16/bin" pg_dump 16
fake "$T/lib/16/bin" pg_restore 16
: >"$T/used"
OMU_PG_LIBDIR="$T/lib" "$SERVER_DIR/backup.sh" >"$T/out" 2>&1
check "the server's own version is used" test "$(sort -u "$T/used")" = 16
check "  ...and the backup is written" test -n "$(find "$T/data/backups" -name 'omu-*.dump')"

# 3. restore.sh refuses a mismatched pg_restore before it creates any database.
cat >"$T/path/createdb" <<EOF
#!/usr/bin/env bash
touch "$T/created"
EOF
chmod +x "$T/path/createdb"
dump="$(find "$T/data/backups" -name 'omu-*.dump' | head -n 1)"
set +e
OMU_PG_LIBDIR="$T/none" "$SERVER_DIR/restore.sh" --dump "$dump" --db omu_check >"$T/out" 2>&1
rc=$?
set -e
check "restore with a newer pg_restore is refused" test "$rc" -ne 0
check "  ...before any database is created" test ! -e "$T/created"

# 4. A client that matches on PATH (no versioned folder) is accepted.
fake "$T/path16" pg_dump 16
fake "$T/path16" pg_restore 16
: >"$T/used"
PATH="$T/path16:$PATH" OMU_PG_LIBDIR="$T/none" "$SERVER_DIR/backup.sh" >"$T/out" 2>&1
check "a matching client on PATH is accepted" test "$(sort -u "$T/used")" = 16

finish
