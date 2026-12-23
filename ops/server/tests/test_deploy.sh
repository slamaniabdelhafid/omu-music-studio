#!/usr/bin/env bash
# deploy.sh with real git and stand-in uv, npm, systemctl and curl: refusals, a fast-forward
# deploy, a refused non-fast-forward, and the roll back when the health check fails. D-202: the uv
# stand-in acts like alembic (the database's revision lives in $T/dbrev), and systemctl like a shell
# without XDG_RUNTIME_DIR while $T/nobus exists.
set -euo pipefail
# shellcheck source=helpers.sh
. "$(dirname "${BASH_SOURCE[0]}")/helpers.sh"

T="$(new_tmp)"
trap 'rm -rf "$T"' EXIT
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid
export GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf GIT_CONFIG_VALUE_0=false
mkdir -p "$T/tools" "$T/work"
LOG="$T/calls.log"
# The stand-ins record each call; curl fails while HEAD is the commit named in $T/bad.
printf '#!/bin/sh\necho "%s $*" >>"%s"\n' npm "$LOG" >"$T/tools/npm"
cat >"$T/tools/curl" <<EOF
#!/bin/sh
if [ -f "$T/bad" ] && [ "\$(git -C "$T/home" rev-parse HEAD)" = "\$(cat "$T/bad")" ]; then exit 22; fi
exit 0
EOF
printf '#!/bin/sh\necho "%s/backup.dump"\n' "$T" >"$T/tools/fake-backup"
cat >"$T/tools/systemctl" <<EOF
#!/bin/sh
echo "systemctl \$*" >>"$LOG"
if [ -f "$T/nobus" ] && [ -z "\$XDG_RUNTIME_DIR" ]; then echo "Failed to connect to bus: No medium found" >&2; exit 1; fi
exit 0
EOF
# uv's warm-up fails while $T/warmup-fails exists (D-102). alembic, as the real one: the database's
# revision must have its file in the checkout, else "Can't locate revision"; upgrade moves the
# database to the checkout's newest revision (named in apps/api/alembic/HEAD_REV, test repo only).
V="$T/home/apps/api/alembic"
cat >"$T/tools/uv" <<EOF
#!/bin/sh
echo "uv \$*" >>"$LOG"
rev="\$(cat "$T/dbrev" 2>/dev/null)"
known() { [ -z "\$rev" ] || grep -qs "^revision: str = \"\$rev\"" "$V"/versions/*.py; }
case "\$*" in
  *warmup.py*) if [ -f "$T/warmup-fails" ]; then echo "no numba" >&2; exit 1; fi ;;
  *"alembic current"*)
    known || { echo "Can't locate revision identified by '\$rev'" >&2; exit 1; }
    if [ -n "\$rev" ]; then echo "\$rev (head)"; fi ;;
  *"alembic upgrade head"*)
    known || { echo "ERROR [alembic.util.messaging] Can't locate revision identified by '\$rev'" >&2; exit 1; }
    if [ -f "$V/HEAD_REV" ]; then cat "$V/HEAD_REV" >"$T/dbrev"; fi ;;
esac
exit 0
EOF
chmod +x "$T"/tools/*

# origin: a bare repo with one commit holding the app folders.
git init -q --bare -b main "$T/origin.git"
git clone -q "$T/origin.git" "$T/work/src" 2>/dev/null
mkdir -p "$T/work/src/apps/api" "$T/work/src/apps/web"
echo one >"$T/work/src/apps/api/version"
echo web >"$T/work/src/apps/web/package.json"
printf '.env\ndata/\n' >"$T/work/src/.gitignore"
git -C "$T/work/src" add -A && git -C "$T/work/src" commit -qm one && git -C "$T/work/src" push -q origin main
push_commit() { # push_commit <text>
  echo "$1" >"$T/work/src/apps/api/version"
  git -C "$T/work/src" commit -qam "$1" && git -C "$T/work/src" push -q origin main
  git -C "$T/work/src" rev-parse HEAD
}

export OMU_HOME="$T/home" OMU_REPO_URL="$T/origin.git" OMU_DEPLOY_BACKUP="$T/tools/fake-backup"
export OMU_UV="$T/tools/uv" OMU_NPM="$T/tools/npm" OMU_SYSTEMCTL="$T/tools/systemctl"
export OMU_UNIT_DIR="$T/units" OMU_HEALTH_TRIES=2 OMU_HEALTH_WAIT=0 OMU_TEST_SKIP_ENV_MODE=1
export PATH="$T/tools:$PATH"
deploy() {
  set +e
  OUT="$("$SERVER_DIR/deploy.sh" "$@" 2>&1)"
  RC=$?
  set -e
}

# --- refusals before anything changes
mkdir -p "$T/home"
deploy
check "no .env: refused" test "$RC" -ne 0
check "no .env: says so" contains "$OUT" ".env missing"
touch "$T/home/.env"
deploy now
check "an argument is refused" contains "$OUT" "takes no arguments"

# --- first deploy: an empty folder with .env becomes the checkout
deploy
check "first deploy succeeds" test "$RC" -eq 0
first="$(git -C "$T/home" rev-parse HEAD)"
check "first deploy checks out origin/main" test "$first" = "$(git -C "$T/origin.git" rev-parse main)"
check ".env is left alone" test -f "$T/home/.env"
check "uv sync --frozen ran" grep -q "uv sync --frozen" "$LOG"
check "migrations ran" grep -q "uv run --no-sync alembic upgrade head" "$LOG"
check "npm ci and build ran" grep -q "npm run build" "$LOG"
check "units restarted" grep -q "systemctl --user restart omu-worker.service" "$LOG"
check "the backup ran first" contains "$OUT" "backup: $T/backup.dump"
check "the worker is part of the health check" grep -q "systemctl --user is-active --quiet omu-worker.service" "$LOG"
check "the audio kernels are warmed after the deploy (D-102)" grep -q "uv run --no-sync python scripts/warmup.py" "$LOG"

# --- nothing new: health only
: >"$LOG"
deploy
check "same commit: ok" test "$RC" -eq 0
check "same commit: no rebuild" test -z "$(grep -E 'npm|uv sync' "$LOG" || true)"
check "same commit: migrates (e.g. after a restore)" grep -q "alembic upgrade head" "$LOG"
check "same commit: restarts the units" grep -q "restart omu-api.service" "$LOG"
check "same commit: warms the audio kernels too (D-108)" grep -q "uv run --no-sync python scripts/warmup.py" "$LOG"
touch "$T/warmup-fails"
deploy
check "same commit, failed warm-up: still succeeds" test "$RC" -eq 0
check "same commit, failed warm-up: says so" contains "$OUT" "warning: warm-up failed"
rm "$T/warmup-fails"

# --- a new commit is fast-forwarded
second="$(push_commit two)"
deploy
check "fast-forward deploy succeeds" test "$RC" -eq 0
check "now at the new commit" test "$(git -C "$T/home" rev-parse HEAD)" = "$second"

# --- D-199: a branch deployed by name, then main again: the server goes back to main
git -C "$T/work/src" checkout -q -b voice
voice="$(echo voice >"$T/work/src/apps/api/voice" && git -C "$T/work/src" add -A && git -C "$T/work/src" commit -qm voice && git -C "$T/work/src" push -q origin voice && git -C "$T/work/src" rev-parse HEAD)"
git -C "$T/work/src" checkout -q main
OMU_BRANCH=voice deploy
check "deploy by name: succeeds" test "$RC" -eq 0
check "deploy by name: at the voice commit" test "$(git -C "$T/home" rev-parse HEAD)" = "$voice"
: >"$LOG"
deploy
check "main again: succeeds" test "$RC" -eq 0
check "main again: back at main's commit (D-193 trap)" test "$(git -C "$T/home" rev-parse HEAD)" = "$second"
check "main again: says it goes back" contains "$OUT" "going back"
check "main again: the voice file is gone" test ! -e "$T/home/apps/api/voice"
check "main again: rebuilt" grep -q "npm run build" "$LOG"

# --- local changes or a tracked .env are refused
echo local >"$T/home/apps/api/version"
deploy
check "local changes: refused" contains "$OUT" "local changes"
git -C "$T/home" checkout -q -- apps/api/version

# --- a non-fast-forward is refused and nothing changes
git -C "$T/home" commit -q --allow-empty -m "local only"
local_head="$(git -C "$T/home" rev-parse HEAD)"
push_commit three >/dev/null
deploy
check "non-fast-forward: refused" contains "$OUT" "not a fast-forward"
check "non-fast-forward: HEAD unchanged" test "$(git -C "$T/home" rev-parse HEAD)" = "$local_head"
git -C "$T/home" reset -q --keep "$second"

# --- the health check fails: back to the previous commit, exit 1
bad="$(push_commit four)"
echo "$bad" >"$T/bad"
deploy
check "failed health: exit 1" test "$RC" -eq 1
check "failed health: rolled back" test "$(git -C "$T/home" rev-parse HEAD)" = "$second"
check "failed health: says migrations are not reverted" contains "$OUT" "Migrations are not reverted"
check "the deploy lock is released" test ! -d "$T/home/data/deploy.lock"

# --- a deploy already running
mkdir -p "$T/home/data/deploy.lock"
deploy
check "a second deploy is refused" contains "$OUT" "another deploy is running"
rmdir "$T/home/data/deploy.lock"

# --- a failed warm-up is a warning, never a failed deploy (D-102)
push_commit five >/dev/null
touch "$T/warmup-fails"
deploy
check "failed warm-up: the deploy still succeeds" test "$RC" -eq 0
check "failed warm-up: says so" contains "$OUT" "warning: warm-up failed"
rm "$T/warmup-fails"

# --- D-202: no XDG_RUNTIME_DIR (a deploy from `sudo -iu omu`, 2026-12-19)
touch "$T/nobus"
before="$(git -C "$T/home" rev-parse HEAD)"
six="$(push_commit six)"
saved_xdg="${XDG_RUNTIME_DIR-}"
unset XDG_RUNTIME_DIR
: >"$LOG"
OMU_RUNTIME_ROOT="$T/no-such-run" deploy
check "no user bus: refused" test "$RC" -ne 0
check "no user bus: says what to export" contains "$OUT" "export XDG_RUNTIME_DIR"
check "no user bus: nothing changed" test "$(git -C "$T/home" rev-parse HEAD)" = "$before"
check "no user bus: refused before the backup" lacks "$OUT" "backup:"
check "no user bus: the lock is released" test ! -d "$T/home/data/deploy.lock"
mkdir -p "$T/run/$(id -u)"
OMU_RUNTIME_ROOT="$T/run" deploy
check "no XDG_RUNTIME_DIR but /run/user/<uid> exists: deploys" test "$RC" -eq 0
check "no XDG_RUNTIME_DIR: says it set it" contains "$OUT" "XDG_RUNTIME_DIR was not set; using $T/run/$(id -u)"
check "no XDG_RUNTIME_DIR: at the new commit" test "$(git -C "$T/home" rev-parse HEAD)" = "$six"
if [[ -n "$saved_xdg" ]]; then export XDG_RUNTIME_DIR="$saved_xdg"; fi
rm "$T/nobus"

# --- D-202: a branch with a new migration, deployed by name (the S3 voice deploy)
mkdir -p "$T/work/src/apps/api/alembic/versions"
printf 'revision: str = "aaaaaaaaaaaa"\n' >"$T/work/src/apps/api/alembic/versions/a.py"
echo aaaaaaaaaaaa >"$T/work/src/apps/api/alembic/HEAD_REV"
git -C "$T/work/src" add -A && git -C "$T/work/src" commit -qm "migration a" && git -C "$T/work/src" push -q origin main
main_a="$(git -C "$T/work/src" rev-parse HEAD)"
deploy
check "main with migration a: deploys" test "$RC" -eq 0
check "main with migration a: database at a" test "$(cat "$T/dbrev")" = aaaaaaaaaaaa
git -C "$T/work/src" checkout -q -b voice2
printf 'revision: str = "bbbbbbbbbbbb"\n' >"$T/work/src/apps/api/alembic/versions/b.py"
echo bbbbbbbbbbbb >"$T/work/src/apps/api/alembic/HEAD_REV"
git -C "$T/work/src" add -A && git -C "$T/work/src" commit -qm "migration b" && git -C "$T/work/src" push -q origin voice2
voice_b="$(git -C "$T/work/src" rev-parse HEAD)"
git -C "$T/work/src" checkout -q main

# the branch fails its health check after migrating: the roll back must not run alembic on main
echo "$voice_b" >"$T/bad"
: >"$LOG"
OMU_BRANCH=voice2 deploy
check "voice fails after migrating: exit 1" test "$RC" -eq 1
check "voice fails: database stays at b (never downgraded)" test "$(cat "$T/dbrev")" = bbbbbbbbbbbb
check "voice fails: back at main's commit" test "$(git -C "$T/home" rev-parse HEAD)" = "$main_a"
check "voice fails: says it skips the migration" contains "$OUT" "not migrating"
check "voice fails: the roll back is healthy (2026-12-19 was NOT healthy)" contains "$OUT" "rolled back to ${main_a:0:7}; healthy"
check "voice fails: no Can't locate revision" lacks "$OUT" "locate revision"
check "voice fails: the roll back restarted the units" test "$(grep -c "restart omu-api.service" "$LOG")" -eq 2
rm "$T/bad"

# the branch deploys; then main: going back would need a downgrade, so it is refused
OMU_BRANCH=voice2 deploy
check "voice deploys: succeeds" test "$RC" -eq 0
check "voice deploys: at the voice commit" test "$(git -C "$T/home" rev-parse HEAD)" = "$voice_b"
: >"$LOG"
deploy
check "main after voice: refused" test "$RC" -ne 0
check "main after voice: says a downgrade is needed" contains "$OUT" "would need a database downgrade"
check "main after voice: names the revision" contains "$OUT" "bbbbbbbbbbbb"
check "main after voice: the server stays at the voice commit" test "$(git -C "$T/home" rev-parse HEAD)" = "$voice_b"
check "main after voice: nothing rebuilt or restarted" test -z "$(grep -E 'npm|uv sync|restart' "$LOG" || true)"
check "main after voice: the lock is released" test ! -d "$T/home/data/deploy.lock"

# after the merge into main, the plain deploy works
git -C "$T/work/src" merge -q --ff-only voice2 && git -C "$T/work/src" push -q origin main
deploy
check "after the merge: main deploys" test "$RC" -eq 0
check "after the merge: at the merged commit" test "$(git -C "$T/home" rev-parse HEAD)" = "$voice_b"

finish
