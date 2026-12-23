#!/usr/bin/env bash
# Checks that need no server: every script is strict, nothing secret-looking is committed, the
# units point where deploy.sh builds, and bootstrap's infra compose matches docker-compose.yml.
set -euo pipefail
# shellcheck source=helpers.sh
. "$(dirname "${BASH_SOURCE[0]}")/helpers.sh"
REPO="$(cd "$SERVER_DIR/../.." && pwd)"

for f in "$SERVER_DIR"/*.sh; do
  [[ "$(basename "$f")" == lib.sh ]] && continue
  check "$(basename "$f") uses set -euo pipefail" grep -q '^set -euo pipefail$' "$f"
  check "$(basename "$f") has a shebang" grep -q '^#!' "$f"
done

# Nothing that looks like a key, token or private key in this folder.
patterns='BEGIN [A-Z ]*PRIVATE KEY|rpa_[A-Za-z0-9]{10,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}'
check "no secret-looking strings" test -z "$(grep -rEl "$patterns" "$SERVER_DIR" --exclude=test_static.sh || true)"

# The units start what deploy.sh builds, from fixed paths, bound to loopback.
units="$SERVER_DIR/units"
check "api unit runs omu.serve" grep -q 'ExecStart=/srv/omu/apps/api/.venv/bin/python -m omu.serve' "$units/omu-api.service"
check "api unit binds loopback" grep -q 'API_HOST=127.0.0.1' "$units/omu-api.service"
check "web unit binds loopback" grep -q 'OMU_WEB_HOST=127.0.0.1' "$units/omu-web.service"
check "web unit's start script exists" test -f "$REPO/apps/web/scripts/serve-standalone.mjs"
check "worker unit runs arq" grep -q 'arq omu.worker.main.WorkerSettings' "$units/omu-worker.service"
for u in api worker web; do
  check "omu-$u has a memory limit" grep -q '^MemoryMax=' "$units/omu-$u.service"
done

# bootstrap.sh's root-owned compose file uses the same images and loopback ports as the repo's.
images() { grep -Eo 'image: [^ ]+' "$1" | sort -u; }
ports() { grep -Eo '"(127\.0\.0\.1|\[::1\]):[0-9]+:[0-9]+"' "$1" | sort -u; }
compose_infra="$(sed -n '/^services:/,/^  api:/p' "$REPO/docker-compose.yml")"
check "same images as docker-compose.yml" test "$(images "$SERVER_DIR/bootstrap.sh")" = "$(images <(printf '%s\n' "$compose_infra"))"
check "same loopback ports as docker-compose.yml" test "$(ports "$SERVER_DIR/bootstrap.sh")" = "$(ports <(printf '%s\n' "$compose_infra"))"
check "no port published on all interfaces" test -z "$(grep -E 'ports:.*"[0-9]+:[0-9]+"' "$SERVER_DIR/bootstrap.sh" || true)"

# ssh: keys only, and omu only ever runs ops.sh.
# shellcheck disable=SC2016 # a literal $LIB, as written in bootstrap.sh
for line in 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' 'PermitUserEnvironment no' \
  'ForceCommand $LIB/ops.sh' 'restrict,command='; do
  check "bootstrap sets: $line" grep -qF "$line" "$SERVER_DIR/bootstrap.sh"
done
check "ufw allows SSH only" test "$(grep -cE '^\s*ufw (allow|limit) ' "$SERVER_DIR/bootstrap.sh")" = 1
check "no automatic reboot" grep -qF 'Automatic-Reboot "false"' "$SERVER_DIR/bootstrap.sh"

# GitHub's host key in bootstrap.sh hashes to the fingerprint GitHub publishes (D-080, source URL in
# bootstrap.sh). Recomputed with ssh-keygen, so a typo in the key itself fails here, not on a server.
github_ed25519_fp='SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU'
github_key="$(sed -n 's/^GITHUB_HOST_KEY="\(.*\)"$/\1/p' "$SERVER_DIR/bootstrap.sh")"
check "GitHub host key is ed25519 for github.com" test "${github_key%% AAAA*}" = "github.com ssh-ed25519"
check "GitHub host key matches the published fingerprint" \
  test "$(printf '%s\n' "$github_key" | ssh-keygen -lf - | awk '{print $2}')" = "$github_ed25519_fp"

finish
