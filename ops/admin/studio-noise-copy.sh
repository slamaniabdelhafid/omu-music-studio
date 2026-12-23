#!/usr/bin/env bash
# Read-only copy of ONE song's Studio takes for the noise check (D-174). Run as admin on the
# server, from the folder holding this script and the four studio-noise-*.sql files:
#   bash studio-noise-copy.sh 'Pluie en ville'
# It writes ONE file, ~/noise.tar (mode 600), holding only:
#   - the takes the song's Studio versions were made from, and those processed versions
#     (the storage keys `studio-noise-keys.sql` returns, nothing else);
#   - meta.csv: what made each version and the raw take's stored measurements (no keys, no secrets);
#   - layout.json: the song's Studio project document(s) (tracks, clips, active versions).
# It changes nothing in the database or in storage (SELECT and COPY TO STDOUT only), keeps its
# working files in a private temporary folder, and removes them when it ends, also on an error.
# Then on the PC:  scp <SERVER_ADMIN_ALIAS>:noise.tar .\data\studio-noise\noise.tar
# and here:        rm ~/noise.tar
set -euo pipefail

title="${1:-}"
if [[ -z "$title" ]]; then
  echo "usage: bash studio-noise-copy.sh 'Song title'" >&2
  exit 2
fi
if [[ "$title" == *"'"* || "$title" == *"\\"* || ${#title} -gt 200 ]]; then
  echo "refused: the title may not contain ' or \\ (and at most 200 characters)" >&2
  exit 2
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sql="${OMU_SQL_DIR:-$here}"
storage="${OMU_STORAGE:-/srv/omu/data/storage}"
out="${OMU_OUT:-$HOME/noise.tar}"
for f in studio-noise-song.sql studio-noise-keys.sql studio-noise-meta.sql studio-noise-layout.sql; do
  [[ -f "$sql/$f" ]] || { echo "missing: $sql/$f (copy it next to this script)" >&2; exit 2; }
done
if [[ -e "$out" ]]; then
  echo "refused: $out already exists (remove it first: rm $out)" >&2
  exit 1
fi

umask 077
work="$(mktemp -d)"
trap 'rm -rf "$work"; rm -f "$out.part"' EXIT

# psql runs as omu (it owns the database login); the SQL comes on stdin, the title as a psql
# variable set on the first line, so no shell quoting reaches the SQL.
run_sql() { # $1: file, rest: psql options
  local file="$1"
  shift
  { printf "\\\\set title '%s'\n" "$title"; cat "$sql/$file"; } |
    sudo -iu omu psql -d omu -X -q -v ON_ERROR_STOP=1 "$@" -f -
}

echo "== the song"
run_sql studio-noise-song.sql | tee "$work/song.txt"
count="$(run_sql studio-noise-song.sql -At | wc -l)"
if [[ "$count" -ne 1 ]]; then
  echo "stopped: $count songs have exactly this title (need 1). Nothing was copied." >&2
  exit 1
fi

run_sql studio-noise-keys.sql -At >"$work/keys.txt"
run_sql studio-noise-meta.sql >"$work/meta.csv"
run_sql studio-noise-layout.sql -At >"$work/layout.json"
n="$(grep -c . "$work/keys.txt" || true)"
if [[ "$n" -lt 2 ]]; then
  echo "stopped: $n audio files found (a take and at least one processed version expected)." >&2
  exit 1
fi
# A storage key is a relative path inside the storage folder: nothing absolute, no "..".
while IFS= read -r key; do
  if [[ ! "$key" =~ ^[A-Za-z0-9._/-]+$ || "$key" == /* || "/$key/" == *"/../"* ]]; then
    echo "stopped: unexpected storage key '$key'. Nothing was copied." >&2
    exit 1
  fi
done <"$work/keys.txt"

# Root reads omu's storage; the archive is written in the private folder, then handed to admin.
sudo tar -cf "$work/noise.tar" -C "$storage" -T "$work/keys.txt" -C "$work" meta.csv layout.json
sudo chown "$(id -u):$(id -g)" "$work/noise.tar"
chmod 600 "$work/noise.tar"

# The archive must hold exactly what was listed: the audio files, meta.csv, layout.json.
{ cat "$work/keys.txt"; printf 'meta.csv\nlayout.json\n'; } | sort >"$work/expected.txt"
tar -tf "$work/noise.tar" | sort >"$work/actual.txt"
if ! cmp -s "$work/expected.txt" "$work/actual.txt"; then
  echo "stopped: the archive holds something else than the list. Nothing was kept." >&2
  diff "$work/expected.txt" "$work/actual.txt" >&2 || true
  exit 1
fi
mv "$work/noise.tar" "$out.part"
mv "$out.part" "$out"
echo "== $out: $n audio files, meta.csv, layout.json ($(du -h "$out" | cut -f1)), mode $(stat -c %a "$out")"
cat <<'NEXT'
Next, on the PC (PowerShell):
  New-Item -ItemType Directory -Force .\data\studio-noise
  scp <SERVER_ADMIN_ALIAS>:noise.tar .\data\studio-noise\noise.tar
  tar -xf .\data\studio-noise\noise.tar -C .\data\studio-noise
NEXT
echo "Then here: rm $out"
