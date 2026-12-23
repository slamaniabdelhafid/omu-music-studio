# shellcheck shell=bash
# Tiny test helpers for ops/server (plain bash; no bats needed). Sourced by the test files.
# shellcheck disable=SC2034 # used by the test files that source this
SERVER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FAILS=0
PASSES=0

pass() { PASSES=$((PASSES + 1)); }
fail() {
  FAILS=$((FAILS + 1))
  printf '  FAIL %s\n' "$*" >&2
}
check() { # check "description" command...
  local what="$1"
  shift
  if "$@"; then pass; else fail "$what"; fi
}
contains() { [[ "$1" == *"$2"* ]]; }
lacks() { [[ "$1" != *"$2"* ]]; }

new_tmp() {
  local d
  d="$(mktemp -d)"
  printf '%s\n' "$d"
}

finish() {
  printf '%s: %d passed, %d failed\n' "$(basename "$0")" "$PASSES" "$FAILS"
  [[ $FAILS -eq 0 ]]
}
