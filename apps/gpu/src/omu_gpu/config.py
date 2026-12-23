"""Settings, all from the environment. The API key comes from a RunPod Secret (never a file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from omu_gpu import voice

# The pod stops itself through RunPod's REST API v2 (D-147), with the pod-scoped RUNPOD_API_KEY
# RunPod puts on every pod. Standard library only; the key goes in a header, never on a command line
# or in a URL. Tried first: runpodctl up to 3.0.x calls REST v1, retired on 2026-11-15, and which
# runpodctl a pod image ships isn't up to OMU. OMU_RUNPOD_API is for the tests only.
API_STOP_SNIPPET = """import json, os, urllib.request
base = os.environ.get('OMU_RUNPOD_API', 'https://api.runpod.io/v2')
req = urllib.request.Request(
    base + '/pods/' + os.environ['RUNPOD_POD_ID'] + '/action',
    data=json.dumps({'action': 'stop'}).encode(),
    method='POST',
    headers={'Authorization': 'Bearer ' + os.environ['RUNPOD_API_KEY'],
             'Content-Type': 'application/json'},
)
urllib.request.urlopen(req, timeout=30).read()
print('stopped through the REST API v2')
"""


class ConfigError(RuntimeError):
    pass


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    api_key: str
    work_dir: Path = Path("/tmp/omu-gpu")  # container disk: wiped when the pod stops  # noqa: S108
    backend: str = "acestep"  # acestep | stub (CPU, for tests and local runs)
    # full: ACE-Step and the voice tools. voice: ACE-Step is not started (session start --voice,
    # D-203), so a song can't be made here and its 11.7 GB stay free for the voice tools.
    mode: str = "full"
    acestep_pid_file: Path = Path("/workspace/.omu/acestep.pid")  # start.sh writes it
    # GPU memory a voice job needs free before it starts; GUESSES (voice.MIN_FREE_GB, D-203).
    min_free_gb: dict[str, float] = field(default_factory=lambda: dict(voice.MIN_FREE_GB))
    acestep_url: str = "http://127.0.0.1:8001"  # ACE-Step's own API, never exposed
    acestep_api_key: str = ""
    acestep_model: str = "acestep-v15-turbo"  # what ACE-Step loads (D-168)
    acestep_lm_model: str = "acestep-5Hz-lm-1.7B"
    demucs_model: str = "htdemucs_ft"
    whisper_model: str = "large-v3"
    max_blob_bytes: int = 60 * 1024 * 1024
    # A voice model or a recordings zip (D-161). Seed-VC's fine-tuned checkpoint is the largest.
    max_model_bytes: int = 1536 * 1024 * 1024
    tools_dir: Path = Path("/workspace/tools")  # applio/, seedvc/, yingmusic/, separator/
    yingmusic_checkpoint: str = "checkpoints/YingMusic-SVC-full.pt"
    chunk_bytes: int = 8 * 1024 * 1024
    queue_max: int = 16
    job_ttl_s: int = 2 * 3600  # temp files older than this are swept (owner-approved, D-058)
    idle_stop_minutes: int = 35  # the server guard's 30, plus 5: the server acts first (D-115)
    # 180 + the server's 15-minute grace for a running song + 5: the server acts first (D-115).
    max_session_minutes: int = 200
    # Tried in order until one succeeds (D-074): the 1.x form first, because the pod's
    # preinstalled runpodctl was 1.14.15 in session 1, then the current 3.x form.
    stop_commands: tuple[tuple[str, ...], ...] = (
        ("python3", "-c", API_STOP_SNIPPET),
        ("runpodctl", "stop", "pod", "$RUNPOD_POD_ID"),
        ("runpodctl", "pod", "stop", "$RUNPOD_POD_ID"),
    )
    failed_auth_limit: int = 10  # per client per minute, then locked out for lockout_s
    lockout_s: int = 300
    extra: dict[str, str] = field(default_factory=dict)

    @staticmethod
    def from_env() -> Settings:
        key = os.environ.get("OMU_GPU_API_KEY", "")
        if len(key) < 32:
            raise ConfigError("OMU_GPU_API_KEY must be set to a random value of at least 32 chars")
        backend = os.environ.get("OMU_GPU_BACKEND", "acestep")
        if backend not in ("acestep", "stub"):
            raise ConfigError(f"OMU_GPU_BACKEND must be acestep or stub, not {backend!r}")
        mode = os.environ.get("OMU_GPU_MODE", "full") or "full"
        if mode not in ("full", "voice"):
            raise ConfigError(f"OMU_GPU_MODE must be full or voice, not {mode!r}")
        env_gb = {  # OMU_GPU_MIN_FREE_GB_TRAIN=12, ..._CONVERT, ..._SEPARATE
            kind: float(os.environ.get(f"OMU_GPU_MIN_FREE_GB_{kind.split('_')[0].upper()}", gb))
            for kind, gb in voice.MIN_FREE_GB.items()
        }
        return Settings(
            api_key=key,
            work_dir=Path(os.environ.get("OMU_GPU_WORK_DIR", "/tmp/omu-gpu")),  # noqa: S108
            backend=backend,
            mode=mode,
            min_free_gb=env_gb,
            acestep_url=os.environ.get("ACESTEP_URL", "http://127.0.0.1:8001"),
            acestep_api_key=os.environ.get("ACESTEP_API_KEY", ""),
            acestep_model=os.environ.get("ACESTEP_DIT_MODEL", "acestep-v15-turbo"),
            acestep_lm_model=os.environ.get("ACESTEP_LM_MODEL", "acestep-5Hz-lm-1.7B"),
            idle_stop_minutes=_int("OMU_GPU_IDLE_STOP_MINUTES", 35),
            max_session_minutes=_int("OMU_GPU_MAX_SESSION_MINUTES", 200),
            job_ttl_s=_int("OMU_GPU_JOB_TTL_S", 2 * 3600),
        )
