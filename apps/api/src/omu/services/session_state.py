"""Where a GPU session stands (D-116), saved on the server so a closed terminal loses nothing.

One small JSON file (`GPU_SESSION_STATE_PATH`, default data/gpu-session.json, mode 600). It holds
no secret: the pod's id and name, the GPU and its price, the owner's limit, the current step and
a short history. `gpu.py session status` (and `session start` run again) reads it, checks RunPod
and .env, and says what to do next.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# The steps of `session start`, in order; `session end` adds its own.
STEPS = (
    "chosen",  # GPU and price shown, owner confirmed, limit set: nothing created yet
    "creating",  # the create request is being sent (a pod may exist from here on)
    "created",  # RunPod gave a pod id; .env and the guard know it
    "running",  # RunPod says RUNNING
    "code_sent",  # the code reached the pod's bootstrap receiver
    "setup",  # setup_pod.sh ran (CUDA check passed)
    "acestep",  # ACE-Step loaded its models
    "checked",  # health (and smoke) passed
    "ready",  # providers switched to the GPU; songs can be made
    "ending",  # session end is terminating the pod
    "ended",  # the pod is gone and .env is back to mock
)


@dataclass
class SessionState:
    session_id: str
    step: str
    pod_name: str
    gpu_type_id: str
    gpu_name: str
    cloud: str
    price_per_hr: float  # GPU plus container disk, as confirmed by the owner
    limit_usd: float  # the owner's limit for this session
    created_at: str
    pod_id: str | None = None
    data_center: str | None = None
    history: list[str] = field(default_factory=list)
    # .env before the session (D-117), to put it back exactly and check it. No values except the
    # idle minutes, which aren't secret. None: not recorded (a file from older code).
    env_lines: int | None = None
    env_sha256: str | None = None
    env_names: list[str] | None = None
    env_idle: str | None = None  # GPU_IDLE_STOP_MINUTES before the session; None: no such line
    # sha256 of the key this session wrote: its line is emptied only while it still holds that key.
    # A hash of 64 random hex characters: the key can't be read back from it.
    written_sha256: str | None = None
    # full: ACE-Step and the voice tools. voice: `session start --voice` (D-203), no ACE-Step on
    # the pod, so its GPU memory is free for voice work; songs can't be made in this session.
    mode: str = "full"

    def note(self, message: str, now: datetime | None = None) -> None:
        stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%d %H:%M:%S UTC")
        self.history.append(f"{stamp} {message}")
        self.history = self.history[-50:]

    def at_least(self, step: str) -> bool:
        return STEPS.index(self.step) >= STEPS.index(step)


def load(path: Path) -> SessionState | None:
    if not path.exists():
        return None
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return SessionState(**data)


def save(path: Path, state: SessionState) -> None:
    """Atomic, mode 600: the old file or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(asdict(state), f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def clear(path: Path) -> None:
    """After `session end`, the file moves aside (kept for the record, never reused)."""
    if path.exists():
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        os.replace(path, path.with_name(f"{path.stem}-{stamp}.done.json"))
