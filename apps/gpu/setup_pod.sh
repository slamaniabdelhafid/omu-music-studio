#!/usr/bin/env bash
# OMU GPU pod setup (D-058). NOT RUN TO THE END YET: session 1 (2026-10-20) stopped before it.
# Safe to re-run: every step checks what is already there. Run it in the background so a
# dropped web terminal doesn't stop it (D-073):  bash bg.sh run setup setup_pod.sh
#
# Where it runs: on the RunPod pod (Secure Cloud, RTX 4090, a network volume mounted at
# /workspace), from the folder this file is in, after `runpodctl receive` put apps/gpu at
# /workspace/omu-gpu. Nothing here needs a GitHub token or any OMU secret: the only secret is
# OMU_GPU_API_KEY, which RunPod injects from a Secret; this script checks its length only.
#
# What it does, in order:
#   1. checks the GPU, the volume and the key (presence/length only, never printed)
#   2. installs uv (pinned) onto the volume
#   3. clones ACE-Step 1.5 at a pinned commit and installs it with its OWN `uv sync --frozen`,
#      its lockfile untouched (a project rule)
#   4. installs omu-gpu with its own lockfile, plus torch/demucs/faster-whisper (`--extra gpu`)
#   5. runs the CUDA self-check: a real 4096x4096 matmul on the GPU, compared with the CPU
#   6. downloads the Demucs and Whisper weights onto the volume (ACE-Step downloads its own
#      on first start, see start.sh)
#   7. creates ACE-Step's internal API key on the volume (random, mode 600; never leaves the pod)
set -euo pipefail
OMU_GPU_API_KEY_SAFE="${OMU_GPU_API_KEY:-}"

ACESTEP_REPO="https://github.com/ace-step/ACE-Step-1.5.git"
ACESTEP_COMMIT="ca1e85fe9430179831e6bc6be790c332190a3866"  # main as of 2026-08-29 (D-049)
UV_VERSION="0.12.23"                                        # released 2026-10-03 (D-054)
WS="/workspace"
HERE="$(cd "$(dirname "$0")" && pwd)"

export UV_INSTALL_DIR="$WS/bin" UV_CACHE_DIR="$WS/.uv-cache" UV_PYTHON_INSTALL_DIR="$WS/.uv-python"
export PATH="$WS/bin:$PATH"
export HF_HOME="$WS/models/hf" TORCH_HOME="$WS/models/torch" ACESTEP_CHECKPOINTS_DIR="$WS/models/acestep"
mkdir -p "$WS/bin" "$WS/models" "$WS/logs" "$WS/.omu"

step() { printf '\n== %s\n' "$*"; }

step "1/7 checks"
command -v nvidia-smi >/dev/null || { echo "no nvidia-smi: is this a GPU pod?"; exit 1; }
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
mountpoint -q "$WS" || echo "warning: $WS is not a separate mount; models will not survive a terminate"
if [ "${#OMU_GPU_API_KEY_SAFE}" -lt 32 ]; then
  echo "OMU_GPU_API_KEY is missing or shorter than 32 characters (set it as a RunPod Secret)"; exit 1
fi
echo "OMU_GPU_API_KEY: present (${#OMU_GPU_API_KEY_SAFE} characters)"
df -h "$WS" | tail -1

step "2/7 uv $UV_VERSION"
if ! uv --version 2>/dev/null | grep -q "$UV_VERSION"; then
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | sh
fi
uv --version

step "3/7 ACE-Step 1.5 at $ACESTEP_COMMIT"
if [ ! -d "$WS/ACE-Step-1.5/.git" ]; then
  git clone "$ACESTEP_REPO" "$WS/ACE-Step-1.5"
fi
git -C "$WS/ACE-Step-1.5" fetch --quiet origin "$ACESTEP_COMMIT"
git -C "$WS/ACE-Step-1.5" checkout --quiet "$ACESTEP_COMMIT"
git -C "$WS/ACE-Step-1.5" status --porcelain | grep -q . && { echo "ACE-Step checkout has local changes: refusing"; exit 1; }
(cd "$WS/ACE-Step-1.5" && uv sync --frozen)

step "4/7 omu-gpu"
(cd "$HERE" && uv sync --frozen --extra gpu --no-dev)

step "5/7 CUDA self-check (a real matmul, not is_available)"
(cd "$HERE" && uv run --no-sync python -c '
from omu_gpu.cuda_check import run_cuda_check
r = run_cuda_check()
print(r)
raise SystemExit(0 if r.ok else 1)
')

step "6/7 Demucs htdemucs_ft and Whisper large-v3 weights"
(cd "$HERE" && uv run --no-sync python -c '
from demucs.pretrained import get_model
get_model("htdemucs_ft")
from faster_whisper import WhisperModel
WhisperModel("large-v3", device="cuda", compute_type="float16")
print("weights ready")
')

step "7/7 ACE-Step internal key"
if [ ! -s "$WS/.omu/acestep.key" ]; then
  umask 077
  openssl rand -hex 32 > "$WS/.omu/acestep.key"
fi
chmod 600 "$WS/.omu/acestep.key"
echo "ACE-Step internal key: present"

du -sh "$WS/models" "$WS/ACE-Step-1.5" "$HERE/.venv" 2>/dev/null || true
echo
echo "Setup done. Start the services with: bash $HERE/bg.sh run start $HERE/start.sh"
