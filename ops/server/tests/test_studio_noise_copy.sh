#!/usr/bin/env bash
# ops/admin/studio-noise-copy.sh (D-174) with a fake sudo and a fake psql: it copies exactly the
# listed takes plus meta.csv and layout.json, refuses odd input, and leaves no working files.
set -euo pipefail
# shellcheck source=helpers.sh
source "$(dirname "${BASH_SOURCE[0]}")/helpers.sh"
SCRIPT="$SERVER_DIR/../admin/studio-noise-copy.sh"
SQL_DIR="$SERVER_DIR/../sql"

setup() { # $1: keys the fake database returns (newline-separated); $2: songs found
  T="$(new_tmp)"
  mkdir -p "$T/bin" "$T/storage/ws1/rec" "$T/storage/ws1/proc" "$T/storage/ws1/other" "$T/tmp" "$T/home"
  printf 'raw take' >"$T/storage/ws1/rec/take.wav"
  printf 'processed' >"$T/storage/ws1/proc/mix.wav"
  printf 'NOT TO BE COPIED' >"$T/storage/ws1/other/secret.env"
  printf '%s\n' "$1" >"$T/keys"
  printf '%s\n' "$2" >"$T/songs"
  cat >"$T/bin/sudo" <<'SH'
#!/usr/bin/env bash
if [[ "$1" == "-iu" ]]; then shift 2; fi
exec "$@"
SH
  cat >"$T/bin/psql" <<'SH'
#!/usr/bin/env bash
sql="$(cat)"
at=0; for a in "$@"; do [[ "$a" == "-At" ]] && at=1; done
[[ "$sql" == "\\set title "* ]] || { echo "no title line" >&2; exit 3; }
case "$sql" in
  *processed_versions*) if [[ $at == 1 ]]; then grep . "$FAKE_DIR/songs" || true; else echo "| song |"; fi ;;
  *"copy ("*) printf 'id,operation\n1,ai_mix\n' ;;
  *"sp.data"*) echo '{"tracks": []}' ;;
  *union*) grep . "$FAKE_DIR/keys" || true ;;
  *) echo "unknown query" >&2; exit 4 ;;
esac
SH
  chmod +x "$T/bin/sudo" "$T/bin/psql"
}

run() { # $1: title
  PATH="$T/bin:$PATH" FAKE_DIR="$T" TMPDIR="$T/tmp" HOME="$T/home" OMU_STORAGE="$T/storage" \
    OMU_SQL_DIR="$SQL_DIR" bash "$SCRIPT" "$1" >"$T/out.txt" 2>&1
}

# 1. One song, a take and its processed version: exactly those, plus meta.csv and layout.json.
setup $'ws1/rec/take.wav\nws1/proc/mix.wav' "s1|Pluie en ville|1|1"
check "the copy succeeds" run "Pluie en ville"
listing="$(tar -tf "$T/home/noise.tar" | sort | tr '\n' ' ')"
check "only the listed files" [ "$listing" == "layout.json meta.csv ws1/proc/mix.wav ws1/rec/take.wav " ]
check "nothing else from storage" lacks "$listing" "secret.env"
if [[ "$(uname -s)" == Linux ]]; then # NTFS (Git Bash on Windows) has no such bits
  check "mode 600" [ "$(stat -c %a "$T/home/noise.tar")" == "600" ]
fi
check "no working files left" [ -z "$(ls -A "$T/tmp")" ]
check "says what to do next" contains "$(cat "$T/out.txt")" "scp <SERVER_ADMIN_ALIAS>:noise.tar"

# 2. It never overwrites an earlier copy.
check "refuses an existing ~/noise.tar" bash -c "! PATH='$T/bin:$PATH' FAKE_DIR='$T' TMPDIR='$T/tmp' HOME='$T/home' OMU_STORAGE='$T/storage' OMU_SQL_DIR='$SQL_DIR' bash '$SCRIPT' 'Pluie en ville' >/dev/null 2>&1"

# 3. A key that leaves the storage folder is refused, and nothing is written.
setup $'ws1/rec/take.wav\nws1/../../etc/passwd' "s1|Pluie en ville|1|1"
if run "Pluie en ville"; then fail "a key with .. must be refused"; else pass; fi
check "says why" contains "$(cat "$T/out.txt")" "unexpected storage key"
check "no archive after a refusal" [ ! -e "$T/home/noise.tar" ]
check "no working files after a refusal" [ -z "$(ls -A "$T/tmp")" ]

# 4. Two songs with that title: stop.
setup $'ws1/rec/take.wav\nws1/proc/mix.wav' $'s1|Pluie en ville|1|1\ns2|pluie en ville|1|0'
if run "Pluie en ville"; then fail "two songs must stop it"; else pass; fi
check "two songs: nothing written" [ ! -e "$T/home/noise.tar" ]

# 5. A title with a quote is refused before anything runs.
setup $'ws1/rec/take.wav\nws1/proc/mix.wav' "s1|x|1|1"
if run "it's"; then fail "a quote must be refused"; else pass; fi

finish
