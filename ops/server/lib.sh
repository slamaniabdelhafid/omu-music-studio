# shellcheck shell=bash
# Shared helpers for OMU's server scripts (docs/server-migration-plan.md). Sourced, not run.
# No secrets live here or in any script in this folder.

# Where the checkout, .env and data/ live. The scripts run as the "omu" user.
OMU_HOME="${OMU_HOME:-/srv/omu}"
OMU_REPO_URL="${OMU_REPO_URL:-<REPO_SSH_URL>}"
OMU_BRANCH="${OMU_BRANCH:-main}"
OMU_DATA="${OMU_DATA:-$OMU_HOME/data}"
OMU_LOG_DIR="${OMU_LOG_DIR:-$OMU_DATA/logs}"
OMU_BACKUP_DIR="${OMU_BACKUP_DIR:-$OMU_DATA/backups}"
# The three services, as systemd user units omu-<name>.service.
OMU_UNITS=(api worker web)

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() {
  log "ERROR: $*"
  exit 1
}

# True when "$1" is one of the unit short names.
is_unit() {
  local u
  for u in "${OMU_UNITS[@]}"; do [[ "$1" == "$u" ]] && return 0; done
  return 1
}

# systemctl/journalctl for the omu user's own manager; overridable in tests.
user_systemctl() { "${OMU_SYSTEMCTL:-systemctl}" --user "$@"; }
user_journalctl() { "${OMU_JOURNALCTL:-journalctl}" --user "$@"; }

# sha256 of a file, hex only.
sha256_of() { sha256sum "$1" | cut -d' ' -f1; }

# Write "<sha256>  <basename>" next to a file, the format `sha256sum -c` reads.
write_sha256() {
  local f="$1"
  (cd "$(dirname "$f")" && sha256sum "$(basename "$f")" >"$(basename "$f").sha256")
}

# Check a file against its .sha256 sidecar; fails when either is missing or they differ.
check_sha256() {
  local f="$1"
  [[ -f "$f" ]] || die "missing: $f"
  [[ -f "$f.sha256" ]] || die "missing checksum file: $f.sha256"
  (cd "$(dirname "$f")" && sha256sum -c --quiet "$(basename "$f").sha256") ||
    die "checksum mismatch: $f"
}

# Postgres client commands. On the server the client tools are installed on the host and reach
# the Compose Postgres on 127.0.0.1:5433 (password in ~/.pgpass, written by bootstrap.sh).
export PGHOST="${PGHOST:-127.0.0.1}"
export PGPORT="${PGPORT:-5433}"
export PGUSER="${PGUSER:-omu}"
OMU_DB="${OMU_DB:-omu}"

# The Postgres client tools that match the SERVER's major version (D-124). A dump made by a newer
# pg_dump can't be restored into an older server: pg_dump 17+ writes `SET transaction_timeout`,
# which Postgres 16 refuses, and restore.sh stops at the first error. That silently turned every
# CI restore into a failure when GitHub's ubuntu-latest moved to Ubuntu 26.04 (pg_dump 18), and it
# would do the same to the server's deploy backups if a newer client were ever installed there.
# Debian/Ubuntu keep each version's tools in /usr/lib/postgresql/<major>/bin; that one is used.
# Without it, the tool on PATH is used only if its major version matches; otherwise it refuses.
OMU_PG_LIBDIR="${OMU_PG_LIBDIR:-/usr/lib/postgresql}"

pg_server_major() {
  local num
  num="$(psql -X -d postgres -tAc 'SHOW server_version_num' 2>/dev/null | tr -d '[:space:]')" ||
    return 1
  [[ "$num" =~ ^[0-9]{5,6}$ ]] || return 1
  printf '%s\n' $((num / 10000))
}

# Print the path of client tool "$1" (pg_dump, pg_restore) for this server, or die.
pg_tool() {
  local name="$1" major path version
  major="$(pg_server_major)" || die "can't reach Postgres to read its version (for $name)"
  path="$OMU_PG_LIBDIR/$major/bin/$name"
  if [[ -x "$path" ]]; then
    printf '%s\n' "$path"
    return 0
  fi
  path="$(command -v "$name")" || die "$name not found; install postgresql-client-$major"
  version="$("$path" --version | grep -oE '[0-9]+' | head -n 1)"
  [[ "$version" == "$major" ]] ||
    die "$name is version $version but the database server is $major: its dumps would not restore into this server. Install postgresql-client-$major (apt-get install postgresql-client-$major)"
  printf '%s\n' "$path"
}
