#!/usr/bin/env bash
# Start ACE-Step's API (internal, 127.0.0.1:$ACESTEP_PORT, default 8002) and omu-gpu (port 8000,
# the only port the pod exposes, through RunPod's HTTPS proxy). Run it in the background (D-073):
#   bash bg.sh run start start.sh  ; the services outlive it either way.
#
# Lessons from the first GPU session (D-111):
# - Port 8001 belongs to nginx in RunPod's PyTorch template, so a /health answer proves nothing.
#   ACE-Step counts as running only when the process this script started (its pid file) is
#   alive AND answers an authenticated call with the internal key. Anything else listening on the
#   port is an error that names the process, never "reused".
# - ACE-Step lazy-loads its models unless ACESTEP_NO_INIT=false: we load them at startup, so the
#   download (about 10 GB, fetch_models.py first, D-166) happens here, and "ready" means loaded.
# Safe to run again: a running ACE-Step from this script is reused (or waited for), and a running
# omu-gpu is replaced (e.g. to change OMU_GPU_IDLE_STOP_MINUTES).
# OMU_GPU_MODE=voice (session start --voice, D-203): ACE-Step is neither downloaded nor started,
# so its 11.7 GB of GPU memory (measured in S3) stay free for the voice tools; omu-gpu refuses songs.
set -euo pipefail
OMU_GPU_API_KEY_SAFE="${OMU_GPU_API_KEY:-}"
WS="${OMU_WS:-/workspace}"  # overridden by the tests only
HERE="$(cd "$(dirname "$0")" && pwd)"
ACESTEP_PORT="${ACESTEP_PORT:-8002}"
ACESTEP_LM_MODEL="${ACESTEP_LM_MODEL:-acestep-5Hz-lm-1.7B}"
POLL_S="${OMU_START_POLL_S:-10}"
WAIT_S="${OMU_START_WAIT_S:-3600}"
OMU_GPU_PORT="${OMU_GPU_PORT:-8000}"  # where the final check looks; omu-gpu itself serves 8000
MODE="${OMU_GPU_MODE:-full}"
case "$MODE" in full | voice) ;; *) echo "OMU_GPU_MODE must be full or voice, not $MODE"; exit 1 ;; esac
export PATH="$WS/bin:$PATH" UV_CACHE_DIR="$WS/.uv-cache" UV_PYTHON_INSTALL_DIR="$WS/.uv-python"
export HF_HOME="$WS/models/hf" TORCH_HOME="$WS/models/torch" ACESTEP_CHECKPOINTS_DIR="$WS/models/acestep"

if [ "${#OMU_GPU_API_KEY_SAFE}" -lt 32 ]; then echo "OMU_GPU_API_KEY missing (RunPod Secret)"; exit 1; fi
ACESTEP_API_KEY="$(cat "$WS/.omu/acestep.key")"
export ACESTEP_API_KEY
PIDFILE="$WS/.omu/acestep.pid"
LOG="$WS/logs/acestep.log"
# The key goes to curl in a header file (mode 600), never on a command line.
HDR="$(umask 077 && mktemp)"
trap 'rm -f "$HDR"' EXIT
printf 'Authorization: Bearer %s\n' "$ACESTEP_API_KEY" >"$HDR"

listener() { ss -ltnpH "sport = :$1" 2>/dev/null | head -n 1; }

ours_alive() { [ -s "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }

acestep_answers() {  # only an ACE-Step holding our key returns 200 here
  local code
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 5 -H @"$HDR" -H 'Content-Type: application/json' \
    -d '{"task_id_list":[]}' "http://127.0.0.1:$ACESTEP_PORT/query_result" || true)"
  [ "$code" = 200 ]
}

loaded() { grep -q "All models initialized successfully" "$LOG" 2>/dev/null; }

# ACE-Step: bound to localhost only, so its raw /v1/audio?path= route is never reachable.
if [ "$MODE" = voice ]; then
  echo "voice mode: ACE-Step is not started (its GPU memory stays free for the voice tools)"
elif ours_alive && loaded && acestep_answers; then
  echo "ACE-Step (pid $(cat "$PIDFILE"), started by this script) is already running on :$ACESTEP_PORT; reusing it"
else
  if ours_alive; then
    echo "ACE-Step (pid $(cat "$PIDFILE"), started by this script) is still starting; waiting for it"
  else
    busy="$(listener "$ACESTEP_PORT")"
    if [ -n "$busy" ]; then
      echo "port $ACESTEP_PORT is in use by another program, not by an ACE-Step this script started:"
      echo "  $busy"
      echo "set ACESTEP_PORT to a free port and run this again"
      exit 1
    fi
    # The models first (D-166): fetch_models.py resumes and retries, where ACE-Step's own download
    # at the pinned commit tries once and later takes any non-empty folder as complete. Same repo
    # and folder ACE-Step uses (<checkout>/checkpoints), so ACE-Step then finds them in place.
    DLLOG="$WS/logs/acestep-download.log"
    echo "downloading ACE-Step's models (about 10 GB; log: $DLLOG)"
    if ! (cd "$WS/ACE-Step-1.5" && uv run --no-sync python "$HERE/fetch_models.py" "$WS/ACE-Step-1.5/checkpoints") \
      </dev/null >"$DLLOG" 2>&1; then
      echo "ACE-Step's models could not be downloaded. Last lines of $DLLOG:"
      tr '\r' '\n' <"$DLLOG" | grep -v '^[[:space:]]*$' | tail -n 20 || true
      exit 1
    fi
    echo "ACE-Step's models are downloaded"
    # Braces: only nohup goes to the background, so $! is ACE-Step's own pid and no copy of this
    # shell keeps the caller's output open.
    (cd "$WS/ACE-Step-1.5" && {
      ACESTEP_API_HOST=127.0.0.1 ACESTEP_API_PORT="$ACESTEP_PORT" \
        ACESTEP_NO_INIT=false ACESTEP_LM_MODEL_PATH="$ACESTEP_LM_MODEL" \
        nohup uv run --no-sync acestep-api </dev/null >"$LOG" 2>&1 &
      echo $! >"$PIDFILE"
    })
    echo "started ACE-Step (pid $(cat "$PIDFILE")) on 127.0.0.1:$ACESTEP_PORT, LM $ACESTEP_LM_MODEL"
  fi
  echo "waiting for ACE-Step to download and load its models (about 10-15 minutes the first time; log: $LOG)"
  started=$SECONDS
  polls=0
  until loaded && acestep_answers; do
    if ! ours_alive; then
      echo "ACE-Step stopped before it was ready. Last lines of $LOG:"
      tail -n 20 "$LOG" 2>/dev/null || true
      exit 1
    fi
    if [ $((SECONDS - started)) -ge "$WAIT_S" ]; then
      echo "ACE-Step was not ready after $((WAIT_S / 60)) minutes: see $LOG"
      exit 1
    fi
    if [ $((polls % 6)) -eq 0 ]; then
      echo "  $(((SECONDS - started) / 60)) min: ACE-Step is loading its models"
    fi
    polls=$((polls + 1))
    sleep "$POLL_S"
  done
  echo "ACE-Step is up, models loaded, after $(((SECONDS - started) / 60)) min"
fi

# The bootstrap receiver (bootstrap.py, D-116) still holds port 8000 at this point: it runs this
# script once with ACESTEP_ONLY=1 to get ACE-Step loaded, closes the port, then runs it again.
if [ "${ACESTEP_ONLY:-}" = 1 ]; then
  if [ "$MODE" = voice ]; then
    echo "ACESTEP_ONLY=1: voice mode, nothing to load; not starting omu-gpu yet"
    exit 0
  fi
  echo "ACESTEP_ONLY=1: ACE-Step is ready; not starting omu-gpu yet"
  exit 0
fi

# omu-gpu: the API key from the RunPod Secret; temp files on the container disk (wiped on stop).
if pkill -f "omu_gpu.app" 2>/dev/null; then sleep 2; fi
(cd "$HERE" && {
  OMU_GPU_BACKEND=acestep OMU_GPU_MODE="$MODE" OMU_GPU_WORK_DIR=/tmp/omu-gpu \
    ACESTEP_URL="http://127.0.0.1:$ACESTEP_PORT" \
    ACESTEP_DIT_MODEL="${ACESTEP_DIT_MODEL:-acestep-v15-turbo}" \
    ACESTEP_LM_MODEL="$ACESTEP_LM_MODEL" \
    OMU_GPU_IDLE_STOP_MINUTES="${OMU_GPU_IDLE_STOP_MINUTES:-35}" \
    nohup uv run --no-sync python -m omu_gpu.app </dev/null >"$WS/logs/omu-gpu.log" 2>&1 &
})

for _ in $(seq 1 "${OMU_START_SETTLE_TRIES:-15}"); do
  if curl -fsS -m 5 "http://127.0.0.1:$OMU_GPU_PORT/health" 2>/dev/null; then
    echo
    if [ "$MODE" = voice ]; then
      echo "omu-gpu is listening on :$OMU_GPU_PORT in voice mode (no ACE-Step; idle stop: ${OMU_GPU_IDLE_STOP_MINUTES:-35} min)."
    else
      echo "omu-gpu is listening on :$OMU_GPU_PORT (ACE-Step on :$ACESTEP_PORT; idle stop: ${OMU_GPU_IDLE_STOP_MINUTES:-35} min)."
    fi
    echo "From the server: gpu.py health"
    exit 0
  fi
  sleep 1
done
echo "omu-gpu did not answer on :$OMU_GPU_PORT: see $WS/logs/omu-gpu.log"
exit 1
