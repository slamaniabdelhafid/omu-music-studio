#!/usr/bin/env bash
# Deploy origin/main to the server (docs/server-migration-plan.md §6). Run as the omu user,
# normally through `ssh <SERVER_OPS_ALIAS> deploy`.
#   1. refuse if .env is tracked or readable by others, or the checkout has local changes
#   2. back up the database (backup.sh) before anything changes
#   3. fetch with the read-only deploy key; fast-forward only
#   4. uv sync --frozen, alembic upgrade head, npm ci, npm run build
#   5. install and restart the units, then health-check the API, the web app and the worker
#   6. warm the audio kernels' cache (scripts/warmup.py) so the first hum isn't slow (D-102),
#      also when already at the target commit (D-108); a failed warm-up is a warning, never a
#      failed deploy
#   7. on any failure in steps 4-5: back to the previous commit, rebuild, restart, exit 1.
#      A migration that already ran is NOT downgraded (that can lose data): the log names the
#      backup to restore by hand if needed. When the database is then at a revision the previous
#      commit doesn't contain, the roll back skips `alembic upgrade` (it would stop at "Can't
#      locate revision"; D-202).
# Refusals before anything changes (D-202): the omu user's systemd can't be reached (from
# `sudo -iu omu`, XDG_RUNTIME_DIR is set here when /run/user/<uid> exists), and "going back" to a
# commit that doesn't contain the database's revision (that would need a downgrade).
set -euo pipefail
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

UV="${OMU_UV:-$HOME/.local/bin/uv}"
[[ -x "$UV" ]] || UV="$(command -v uv || echo uv)"
NPM="${OMU_NPM:-npm}"
BACKUP="${OMU_DEPLOY_BACKUP:-$HERE/backup.sh}"
HEALTH_TRIES="${OMU_HEALTH_TRIES:-30}"
HEALTH_WAIT="${OMU_HEALTH_WAIT:-2}"
RUNTIME_ROOT="${OMU_RUNTIME_ROOT:-/run/user}" # tests point this at a temporary folder
MIGRATE=1 # 0 only for a roll back to a commit that doesn't know the database's revision
API_URL=http://127.0.0.1:8000/healthz
WEB_URL=http://127.0.0.1:3000/

preflight_checks() {
  cd "$OMU_HOME"
  [[ -f .env ]] || die ".env missing in $OMU_HOME (create it, mode 600, before the first deploy)"
  if [[ "${OMU_TEST_SKIP_ENV_MODE:-0}" != 1 ]]; then
    local mode
    mode="$(stat -c %a .env)"
    [[ "$mode" == 600 || "$mode" == 400 ]] || die ".env is mode $mode; run chmod 600 .env"
  fi
  if [[ -d .git ]]; then
    if git ls-files --error-unmatch .env >/dev/null 2>&1; then die ".env is tracked by git"; fi
    [[ -z "$(git status --porcelain --untracked-files=no)" ]] ||
      die "the checkout has local changes; refusing (git status in $OMU_HOME)"
  fi
}

# D-202: `systemctl --user` needs XDG_RUNTIME_DIR. `ssh <SERVER_OPS_ALIAS>` sets it; `sudo -iu omu` doesn't,
# and every unit step then fails with "Failed to connect to bus: No medium found" (2026-12-19).
user_manager_check() {
  local dir
  dir="$RUNTIME_ROOT/$(id -u)"
  if [[ -z "${XDG_RUNTIME_DIR:-}" && -d "$dir" ]]; then
    export XDG_RUNTIME_DIR="$dir"
    log "XDG_RUNTIME_DIR was not set; using $dir"
  fi
  user_systemctl show-environment >/dev/null 2>&1 ||
    die "can't reach the omu user's systemd (systemctl --user). From sudo -iu omu, first run: export XDG_RUNTIME_DIR=/run/user/\$(id -u). Nothing changed"
}

# The database's alembic revision(s), read with the migrations of the checkout as it is now.
# Fails when alembic can't answer (database down, or a revision this checkout doesn't contain).
db_revisions() {
  local out
  out="$(cd "$OMU_HOME/apps/api" && "$UV" run --no-sync alembic current 2>/dev/null)" || return 1
  grep -oE '^[0-9a-f]{12}' <<<"$out" || true
}

# True when every revision in "$2" (one per line) has its migration file in commit "$1".
knows_revisions() {
  local commit="$1" rev
  while read -r rev; do
    [[ -z "$rev" ]] && continue
    git grep -qE "^revision(: str)? = \"$rev\"" "$commit" -- 'apps/api/alembic/versions/*.py' || return 1
  done <<<"$2"
}

build() {
  (cd "$OMU_HOME/apps/api" && "$UV" sync --frozen) || return 1
  if [[ $MIGRATE -eq 1 ]]; then
    (cd "$OMU_HOME/apps/api" && "$UV" run --no-sync alembic upgrade head) || return 1
  fi
  (cd "$OMU_HOME/apps/web" && "$NPM" ci --no-audit --no-fund) || return 1
  (cd "$OMU_HOME/apps/web" && "$NPM" run build) || return 1
  "$HERE/services.sh" install || return 1
}

healthy() {
  local i
  for ((i = 1; i <= HEALTH_TRIES; i++)); do
    if curl -fsS -o /dev/null "$API_URL" && curl -fsS -o /dev/null "$WEB_URL" &&
      user_systemctl is-active --quiet omu-worker.service; then
      return 0
    fi
    sleep "$HEALTH_WAIT"
  done
  return 1
}

warm_up() {
  local out
  if out="$(cd "$OMU_HOME/apps/api" && "$UV" run --no-sync python scripts/warmup.py 2>&1)"; then
    log "${out:-warm-up done}"
  else
    log "warning: warm-up failed (the first hum will just be slow): ${out:-no output}"
  fi
}

release() {
  build && "$HERE/services.sh" restart all && healthy
}

main() {
  [[ $# -eq 0 ]] || die "deploy.sh takes no arguments"
  mkdir -p "$OMU_DATA"
  mkdir "$OMU_DATA/deploy.lock" 2>/dev/null || die "another deploy is running ($OMU_DATA/deploy.lock)"
  trap 'rmdir "$OMU_DATA/deploy.lock"' EXIT
  preflight_checks
  user_manager_check

  local prev="" backup target
  if [[ -d .git ]]; then
    prev="$(git rev-parse HEAD)"
  else
    git init -q -b "$OMU_BRANCH"
    git remote add origin "$OMU_REPO_URL"
  fi
  backup="$("$BACKUP" | tail -n 1)" || die "backup failed; nothing changed"
  log "backup: ${backup:-none}"

  git fetch -q origin "$OMU_BRANCH" || die "git fetch failed; nothing changed"
  target="$(git rev-parse FETCH_HEAD)"
  if [[ -n "$prev" && "$prev" == "$target" ]]; then
    # Nothing new to build: migrate (e.g. after a restore) and restart, then check health.
    log "already at ${target:0:7}; migrating and restarting only"
    (cd "$OMU_HOME/apps/api" && "$UV" run --no-sync alembic upgrade head) || die "migration failed"
    "$HERE/services.sh" restart all || die "restart failed"
    healthy || die "services are not healthy at ${target:0:7}"
    log "healthy at ${target:0:7}"
    warm_up # also here: a re-deploy is how a fix outside the code (a system library) is checked
    return 0
  fi
  if [[ -z "$prev" ]]; then
    git checkout -q -B "$OMU_BRANCH" FETCH_HEAD
  elif git merge-base --is-ancestor "$target" "$prev"; then
    # D-199: the target is behind the checkout, so another branch was deployed by name
    # (OMU_BRANCH=work/voice). A fast-forward would do nothing and keep building that code.
    # Go back to the target; a failed health check below returns to $prev as usual.
    # D-202: refuse when the database is at a revision the target doesn't contain: its
    # `alembic upgrade head` would stop at "Can't locate revision". That needs a downgrade or a merge.
    local revs
    revs="$(db_revisions)" || die "can't read the database's revision (alembic current); nothing changed"
    knows_revisions "$target" "$revs" ||
      die "going back to ${target:0:7} would need a database downgrade: the database is at $(tr '\n' ' ' <<<"$revs")which ${target:0:7} doesn't contain. Nothing changed; the server stays at ${prev:0:7}. Merge the branch into $OMU_BRANCH first"
    git reset -q --keep "$target" || die "could not go back to ${target:0:7}; nothing changed"
    log "going back: ${target:0:7} is behind ${prev:0:7} (another branch was deployed by name)"
  else
    git merge -q --ff-only FETCH_HEAD || die "origin/$OMU_BRANCH is not a fast-forward of ${prev:0:7}; nothing changed"
  fi
  [[ "$(git rev-parse HEAD)" == "$target" ]] || die "the checkout is at $(git rev-parse --short HEAD), not ${target:0:7}"
  log "code ${prev:0:7} -> ${target:0:7}"

  if release; then
    log "deployed ${target:0:7}; healthy"
    warm_up
    return 0
  fi
  log "deploy of ${target:0:7} failed"
  [[ -n "$prev" ]] || die "first deploy failed; nothing to roll back to"
  # D-202: read the revision while the failed commit (whose migrations ran) is checked out.
  local now_revs
  if now_revs="$(db_revisions)" && ! knows_revisions "$prev" "$now_revs"; then
    MIGRATE=0
    log "roll back: the database is at $(tr '\n' ' ' <<<"$now_revs")which ${prev:0:7} doesn't contain; not migrating (the migration stays; backup: $backup)"
  fi
  git reset -q --keep "$prev"
  if release; then
    log "rolled back to ${prev:0:7}; healthy. Migrations are not reverted; backup: $backup"
  else
    log "rolled back to ${prev:0:7} but it is NOT healthy; check: ssh <SERVER_OPS_ALIAS> status / logs"
  fi
  return 1
}
main "$@"
exit $?
