#!/usr/bin/env bash
# ops.sh, the forced command: exactly five request forms, no arguments, no environment.
set -euo pipefail
# shellcheck source=helpers.sh
. "$(dirname "${BASH_SOURCE[0]}")/helpers.sh"

T="$(new_tmp)"
trap 'rm -rf "$T"' EXIT
LIB="$T/lib"
mkdir -p "$LIB" "$T/home/data" "$T/tools" "$T/evil"
cp "$SERVER_DIR/ops.sh" "$SERVER_DIR/lib.sh" "$LIB/"
# Stand-ins for the scripts and commands ops.sh hands over to: each prints what it was given.
for s in services.sh deploy.sh backup.sh; do
  printf '#!/bin/sh\necho "called %s $*"\n' "$s" >"$LIB/$s"
done
for c in systemctl journalctl; do
  printf '#!/bin/sh\necho "called %s $*"\n' "$c" >"$T/tools/$c"
done
# What an attacker would like to run instead.
for c in systemctl journalctl readlink env id; do
  printf '#!/bin/sh\necho EVIL >>"%s/evil/ran"\n' "$T" >"$T/evil/$c"
done
printf 'echo EVIL >>"%s/evil/ran"\n' "$T" >"$T/evil/bash_env.sh"
chmod +x "$LIB"/*.sh "$T"/tools/* "$T"/evil/*
printf 'OMU_HOME=%s\nOMU_USER_HOME=%s\nOMU_TOOLS_DIR=%s\n' "$T/home" "$T/home" "$T/tools" >"$LIB/ops.conf"

ops() { # ops "<SSH_ORIGINAL_COMMAND>" [args...] -> output; exit code in $RC
  local req="$1"
  shift
  set +e
  OUT="$(SSH_ORIGINAL_COMMAND="$req" "$LIB/ops.sh" "$@" 2>&1)"
  RC=$?
  set -e
}

# --- accepted, each handed to the right place
ops status
check "status runs services.sh status" contains "$OUT" "called services.sh status"
ops deploy
check "deploy runs deploy.sh with no arguments" contains "$OUT" "called deploy.sh "
ops backup-now
check "backup-now runs backup.sh --storage" contains "$OUT" "called backup.sh --storage"
ops "logs worker"
check "logs worker reads omu-worker's journal" contains "$OUT" "called journalctl --user -u omu-worker.service -n 200"
ops "restart web"
check "restart web restarts omu-web" contains "$OUT" "called systemctl --user restart omu-web.service"
check "accepted requests exit 0" test "$RC" -eq 0

# --- refused: anything that isn't exactly one of the five forms
# shellcheck disable=SC2016 # the literal $(id) is the point
refused=(
  "" "status now" "deploy --force" "backup-now --storage" "logs" "logs db" "logs api 500"
  "restart" "restart postgres" "restart api; id" "deploy && id" "status|id" 'status$(id)'
  "status " " status" "logs  api" "LOGS api" "Status" "status"$'\n'"id" "sh -c id"
  "scp -t /srv/omu" "rsync --server . /" "$(printf 'x%.0s' {1..80})"
)
for req in "${refused[@]}"; do
  ops "$req"
  check "refused: $(printf '%q' "$req")" test "$RC" -eq 64
  check "nothing ran for $(printf '%q' "$req")" lacks "$OUT" "called "
done
check "refusals are logged" grep -q "refused request=" "$T/home/data/logs/ops.log"
check "acceptances are logged" grep -q "accepted request=status" "$T/home/data/logs/ops.log"

# --- no arguments of its own
ops status extra
check "an argument is refused" test "$RC" -eq 64
check "an argument runs nothing" lacks "$OUT" "called "
ops status --clean-environment extra
check "the sentinel plus more is refused" test "$RC" -eq 64

# --- no environment: what the client might send is ignored
ops_env() {
  set +e
  OUT="$(env "$@" SSH_ORIGINAL_COMMAND="restart api" "$LIB/ops.sh" 2>&1)"
  RC=$?
  set -e
}
ops_env PATH="$T/evil:$PATH" OMU_HOME=/nonexistent OMU_TOOLS_DIR="$T/evil" \
  BASH_ENV="$T/evil/bash_env.sh" ENV="$T/evil/bash_env.sh"
# (No LD_PRELOAD: the dynamic loader acts on it before any script runs, so no script can refuse
# it. sshd never passes it from the client; Ubuntu accepts only LANG and LC_* there.)
check "with hostile variables the request still goes to the configured tools" \
  contains "$OUT" "called systemctl --user restart omu-api.service"
check "no hostile command or BASH_ENV ran" test ! -e "$T/evil/ran"
ops_env 'BASH_FUNC_systemctl%%=() { echo EVIL; }'
check "an exported function is not used" lacks "$OUT" "EVIL"

# The environment the handed-over command sees is the clean one.
printf '#!/bin/sh\nenv | sort\n' >"$LIB/services.sh"
set +e
OUT="$(env SECRET_FROM_CLIENT=1 OMU_TOOLS_DIR=/x SSH_ORIGINAL_COMMAND=status "$LIB/ops.sh" 2>&1)"
set -e
check "client variables don't reach the command" lacks "$OUT" "SECRET_FROM_CLIENT"
check "OMU_HOME comes from ops.conf" contains "$OUT" "OMU_HOME=$T/home"

# --- ops.conf only accepts its own keys
printf 'BASH_ENV=/x\n' >>"$LIB/ops.conf"
ops status
check "an unknown ops.conf key stops it" test "$RC" -eq 70

finish
