#!/usr/bin/env bash
# OMU voice tools on the GPU pod (D-161). First real run: GPU session S3, 2026-12-19 (D-203).
# Run it in the background (D-073):  bash bg.sh run voice setup_voice.sh separator applio seedvc
#
# The setup_voice job runs it (voice.py bench does that first; no web terminal needed).
# Arguments: which tools to install (any of: separator applio seedvc yingmusic). Each one goes
# into $TOOLS/<name> with its OWN venv; nothing is shared with ACE-Step or omu-gpu, and no
# tool's code is changed. Safe to re-run: done steps are skipped.
#
# Licences (docs/VOICE-CONVERSION.md, NOTICES):
#   separator  python-audio-separator v0.49.1, MIT; Kim's MelBand RoFormer weights
#   applio     MIT (+ its Terms of Use): the owner's own voice only
#   seedvc     GPL-3.0: run as a separate program, its code never copied into OMU
#   yingmusic  code MIT, weights CC-BY-NC-4.0: non-commercial use only, never a paid product
#
# What S3 (2026-12-19) found, and the fix here (D-203):
#   - audio-separator 0.49.1 imports audioread without listing it (librosa 0.11 dropped it):
#     audioread is installed with it, pinned.
#   - Seed-VC's and YingMusic's requirements.txt start with three "torch --pre --index-url
#     .../nightly/cu126" lines, which uv can't read. They are installed from a cleaned copy (no
#     nightly lines) with their own torch==2.4.0 pins from the CUDA 12.1 index. NOT VERIFIED on a
#     pod yet.
# Known risks, not fixed here:
#   - Seed-VC and YingMusic download their base models from Hugging Face on first use.
#   - No network volume this week: everything here is gone when the pod is terminated, so each
#     session that needs a tool installs it again (time is in the session plans).
set -euo pipefail

TOOLS="${OMU_TOOLS_DIR:-/workspace/tools}"
WS="/workspace"
export UV_CACHE_DIR="$WS/.uv-cache" UV_PYTHON_INSTALL_DIR="$WS/.uv-python" PATH="$WS/bin:$PATH"
export HF_HOME="$WS/models/hf"
mkdir -p "$TOOLS"

SEPARATOR_VERSION="0.49.1"
AUDIOREAD_VERSION="3.1.0"  # imported by audio-separator, not in its dependencies (S3)
TORCH_CU121="https://download.pytorch.org/whl/cu121"  # torch 2.4.0 for Seed-VC and YingMusic
SEPARATOR_MODEL="vocals_mel_band_roformer.ckpt"
APPLIO_REPO="https://github.com/IAHispano/Applio.git"
APPLIO_COMMIT="804d930565bce5ef1399a4a9b460fb1f7504fc17"     # 2026-12-06, release 3.7.2 line
SEEDVC_REPO="https://github.com/Plachtaa/seed-vc.git"
SEEDVC_COMMIT="51383efd921027683c89e5348211d93ff12ac2a8"     # 2025-04-20 (repo archived)
YING_REPO="https://github.com/GiantAILab/YingMusic-SVC.git"
YING_COMMIT="4974a80c6044c4557059548409379f6365129f88"       # 2025-12-29
YING_CHECKPOINT="YingMusic-SVC-full.pt"                       # on HF: GiantAILab/YingMusic-SVC

step() { printf '\n== %s\n' "$*"; }
command -v uv >/dev/null || { echo "uv missing: run setup_pod.sh first"; exit 1; }

clone() {  # clone <repo> <commit> <dir>: pinned, refuses local changes
  [ -d "$3/.git" ] || git clone --quiet "$1" "$3"
  git -C "$3" fetch --quiet origin "$2"
  git -C "$3" checkout --quiet "$2"
  if git -C "$3" status --porcelain --untracked-files=no | grep -q .; then
    echo "$3 has local changes: refusing"; exit 1
  fi
}

# Seed-VC and YingMusic (S3): their requirements.txt opens with nightly torch lines uv can't parse
# ("Expected --hash, found --pre"), then pins torch==2.4.0 itself. The cleaned copy drops every
# line with --pre, an index option or "nightly", keeps the rest as written, and must still pin
# torch, which then comes from the CUDA 12.1 index. Their own file in the clone is not changed.
clean_requirements() {  # clean_requirements <in> <out>
  grep -vE -- '--pre|--index-url|--extra-index-url|nightly' "$1" >"$2" || true
  if ! grep -qE '^torch==' "$2"; then
    echo "no torch== pin left in the cleaned requirements: the tool's file has changed"
    return 1
  fi
}
install_cleaned() {  # install_cleaned <dir> <tool>
  local req="$TOOLS/$2.requirements.cleaned.txt"
  clean_requirements "$1/requirements.txt" "$req"
  echo "installing from $req ($(wc -l <"$req") lines; torch from $TORCH_CU121)"
  (cd "$1" && VIRTUAL_ENV="$1/.venv" uv pip install --quiet -r "$req" \
    --extra-index-url "$TORCH_CU121" --index-strategy unsafe-best-match)
}

# Each tool installs in its own subshell: one failing (YingMusic's torch pins, say) doesn't stop the
# others. Results go to STATUS_FILE as JSON ({"applio": "ok", "yingmusic": "failed"}), which the
# setup_voice job returns.
STATUS_FILE="${STATUS_FILE:-$TOOLS/setup.json}"
# Why a tool failed: its last error line, as JSON ({"seedvc": "error: ..."}), for the server.
REASONS_FILE="${REASONS_FILE:-$TOOLS/setup-errors.json}"
# Every tool's install output stays on the pod in LOGS (until the pod is terminated); the whole of
# this run goes to LOGS/setup_voice.log and, when LOG_FILE is set, to LOG_FILE too: the
# setup_voice job returns that copy to the server (D-203).
LOGS="${OMU_GPU_LOGS:-$WS/logs}"
RUN_LOG="$LOGS/setup_voice.log"
mkdir -p "$LOGS"
results=()
reasons=()

json_str() {  # a JSON string: backslashes and quotes escaped, control characters dropped
  printf '"%s"' "$(printf '%s' "$1" | tr -d '\000-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"
}

reason() {  # the last line of a tool's log that looks like an error, else its last line
  local line
  line="$(grep -E -i 'error|failed|not found|no module|refusing|missing' "$1" | grep -v '^!! ' | tail -n 1 || true)"
  [ -n "$line" ] || line="$(grep -v '^[[:space:]]*$' "$1" | tail -n 1 || true)"
  printf '%s' "${line:0:300}"
}
install() {
  local tool="$1"
  case "$tool" in
  separator)
    step "separator: audio-separator $SEPARATOR_VERSION + $SEPARATOR_MODEL"
    D="$TOOLS/separator"; mkdir -p "$D/models"
    [ -x "$D/.venv/bin/python" ] || uv venv --quiet --python 3.12 "$D/.venv"
    VIRTUAL_ENV="$D/.venv" uv pip install --quiet "audio-separator[gpu]==$SEPARATOR_VERSION" \
      "audioread==$AUDIOREAD_VERSION"
    "$D/.venv/bin/audio-separator" --download_model_only -m "$SEPARATOR_MODEL" --model_file_dir "$D/models"
    ;;
  applio)
    step "applio at $APPLIO_COMMIT"
    D="$TOOLS/applio"; clone "$APPLIO_REPO" "$APPLIO_COMMIT" "$D"
    # As Applio's own run-install.sh does: Python 3.12, its requirements, the cu128 wheels.
    [ -x "$D/.venv/bin/python" ] || uv venv --quiet --python 3.12 "$D/.venv"
    (cd "$D" && VIRTUAL_ENV="$D/.venv" uv pip install --quiet -r requirements.txt \
      --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match)
    # Its pretrained HiFi-GAN weights and the rmvpe/contentvec models (no .exe on Linux).
    (cd "$D" && .venv/bin/python -c "import core; print(core.run_prerequisites_script(True, True, False))")
    ;;
  seedvc)
    step "seed-vc at $SEEDVC_COMMIT"
    D="$TOOLS/seedvc"; clone "$SEEDVC_REPO" "$SEEDVC_COMMIT" "$D"
    [ -x "$D/.venv/bin/python" ] || uv venv --quiet --python 3.10 "$D/.venv"  # its README: 3.10
    install_cleaned "$D" seedvc
    ;;
  yingmusic)
    step "yingmusic-svc at $YING_COMMIT (weights CC-BY-NC-4.0: non-commercial use only)"
    D="$TOOLS/yingmusic"; clone "$YING_REPO" "$YING_COMMIT" "$D"
    [ -x "$D/.venv/bin/python" ] || uv venv --quiet --python 3.10 "$D/.venv"  # its README: 3.10
    install_cleaned "$D" yingmusic
    if ! command -v sox >/dev/null || ! command -v ffmpeg >/dev/null; then
      apt-get update -qq && apt-get install -y -qq sox libsox-fmt-all ffmpeg
    fi
    mkdir -p "$D/checkpoints"
    [ -f "$D/checkpoints/$YING_CHECKPOINT" ] || "$D/.venv/bin/python" -c \
      "from huggingface_hub import hf_hub_download as d; d('GiantAILab/YingMusic-SVC', '$YING_CHECKPOINT', local_dir='$D/checkpoints')"
    ;;
  *) echo "unknown tool: $tool (separator applio seedvc yingmusic)"; return 1 ;;
  esac
}

gpu_check() {  # a real matmul with the tool's own torch (a project rule)
  [ "$1" = separator ] && return 0
  "$TOOLS/$1/.venv/bin/python" -c "
import torch; a = torch.randn(2048, 2048, device='cuda'); b = (a @ a).sum().item()
assert b == b, 'NaN'; print('$1', torch.__version__, torch.cuda.get_device_name(0), 'matmul ok')"
}

: >"$RUN_LOG.tmp"
for tool in "$@"; do
  TOOL_LOG="$LOGS/setup_voice-$tool.log"
  # Not `if ( ... )`: bash ignores set -e inside a condition, so a failing step wouldn't stop.
  set +e
  (set -euo pipefail; install "$tool"; gpu_check "$tool") 2>&1 | tee "$TOOL_LOG"
  rc=${PIPESTATUS[0]}
  set -e
  if [ "$rc" -eq 0 ]; then
    results+=("$(json_str "$tool"): \"ok\"")
  else
    why="$(reason "$TOOL_LOG")"
    echo "!! $tool failed (exit $rc): $why" | tee -a "$TOOL_LOG"
    results+=("$(json_str "$tool"): \"failed\"")
    reasons+=("$(json_str "$tool"): $(json_str "exit $rc: $why")")
  fi
  cat "$TOOL_LOG" >>"$RUN_LOG.tmp"
done

(IFS=,; printf '{%s}\n' "${results[*]}") > "$STATUS_FILE"
(IFS=,; printf '{%s}\n' "${reasons[*]:-}") > "$REASONS_FILE"
mv -f "$RUN_LOG.tmp" "$RUN_LOG"
if [ -n "${LOG_FILE:-}" ]; then cp -f "$RUN_LOG" "$LOG_FILE"; fi
cat "$STATUS_FILE"
