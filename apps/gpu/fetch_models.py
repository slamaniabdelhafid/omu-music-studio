"""Download ACE-Step's models before ACE-Step starts (D-166). Standard library plus the
huggingface_hub of ACE-Step's own environment (0.36.0 with hf-xet 1.2.0 in its lockfile at the
pinned commit).

Why not leave it to ACE-Step: at the pinned commit its server downloads with one
`snapshot_download` call, no retry and no timeout of its own, falls back to ModelScope on any error,
and later treats any non-empty model folder as complete (`acestep/api/model_download.py`).

Each try runs in a child process that is stopped when the folder hasn't grown for STALL_S: a call
that never returns would otherwise never reach the next try.

Plain HTTPS, not hf-xet (HF_HUB_DISABLE_XET=1). Measured on 2026-12-12 with these versions and
this repo name (redirected to ACE-Music/Ace-Step1.5): hf-xet held a 337 MB file in memory for about
55 s, with no growth on disk, in the cache or in the log, then wrote it at once, so a stalled
download and a live one look the same; it also fetched a partial file again from zero. Plain HTTPS
wrote 10 MiB blocks as they came and a second try continued the partial file (20 -> 30 MiB).

Usage (start.sh, from ACE-Step's checkout): uv run --no-sync python fetch_models.py <checkpoints>
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# The repo now lives at ACE-Music/Ace-Step1.5; Hugging Face redirects the old name (checked
# 2026-12-12). ACE-Step's code asks for this name, so the files land where it looks.
REPO = "ACE-Step/Ace-Step1.5"
# main on 2026-12-12: 28 files, 10.09 GB (turbo DiT 4.79, LM 1.7B 3.76, text encoder 1.21,
# VAE 0.34). No XL model: that's a separate repo, and ACE-Step doesn't fetch it by default.
REVISION = "19671f406d603126926c1b7e2adc169acbcade22"
TRIES = 3
# No new 10 MiB block for 60 s (under 0.17 MB/s: 10 GB would take 16 hours): stop the try. With the
# 5 s and 10 s pauses, three dead tries take about 4 minutes, then start.sh fails and the session
# ends itself (the owner's limit: about 5 minutes from the failure).
STALL_S = 60.0
POLL_S = 5.0
MAX_TOTAL_S = 25 * 60.0  # a download that keeps trickling ends here (10 GB at 7 MB/s or more)


# Read when huggingface_hub is imported; the same on every pod, whatever the image or a template
# sets (D-167). RunPod's base image (runpod/containers v1.4.0, our tag) sets
# HF_HUB_ENABLE_HF_TRANSFER=1, and ACE-Step's environment has no hf_transfer: with it on, every
# plain download raised ValueError at the first file (S1 retry, 2026-12-12). It also sets
# HF_XET_HIGH_PERFORMANCE=1, which only hf-xet reads (off here). Proxies are kept.
CHILD_ENV = {
    "HF_HUB_DISABLE_XET": "1",
    "HF_HUB_ENABLE_HF_TRANSFER": "0",
    "HF_HUB_OFFLINE": "0",
    "HF_ENDPOINT": "https://huggingface.co",
}
DROPPED = ("TRANSFORMERS_OFFLINE",)  # huggingface_hub reads it as HF_HUB_OFFLINE
SHOWN = ("HF_HOME", "HF_HUB_CACHE", *CHILD_ENV, *DROPPED, "HF_XET_HIGH_PERFORMANCE")
SECRET = ("HF_TOKEN", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY")  # set/unset only


def settings_line() -> str:
    """What could change the download, as this pod has it: values, or set/unset for anything that
    may hold a secret (a token, a proxy's password)."""
    parts = []
    for k in SHOWN:
        v = os.environ.get(k)
        if v is None:
            parts.append(f"{k} unset")
        elif k in CHILD_ENV and v != CHILD_ENV[k]:
            parts.append(f"{k}={v} (the child uses {CHILD_ENV[k]})")
        elif k in DROPPED:
            parts.append(f"{k}={v} (dropped for the child)")
        else:
            parts.append(f"{k}={v}")
    parts += [f"{k} {'set' if os.environ.get(k) else 'unset'}" for k in SECRET]
    return "model download: settings: " + ", ".join(dict.fromkeys(parts))


def once(dest: str) -> None:
    """One try, in this process (the child)."""
    from huggingface_hub import snapshot_download

    snapshot_download(
        repo_id=REPO, revision=REVISION, local_dir=dest
    )  # HF_HUB_DISABLE_XET from child()


def size(dest: str) -> int:
    root = Path(dest)
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) if root.exists() else 0


def child(dest: str) -> Any:
    env = {k: v for k, v in os.environ.items() if k not in DROPPED} | CHILD_ENV
    return subprocess.Popen([sys.executable, __file__, "--once", dest], env=env)  # noqa: S603


def main(
    dest: str,
    tries: int = TRIES,
    start: Callable[[str], Any] = child,
    measure: Callable[[str], int] = size,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
    stall_s: float = STALL_S,
    max_total_s: float = MAX_TOTAL_S,
) -> int:
    began = clock()
    print(settings_line(), flush=True)
    for n in range(1, tries + 1):
        print(f"model download: try {n} of {tries} ({REPO} at {REVISION[:8]})", flush=True)
        proc = start(dest)
        last, since, stalled = measure(dest), clock(), False
        while proc.poll() is None:
            sleep(POLL_S)
            now = measure(dest)
            if now > last:
                last, since = now, clock()
            elif clock() - since >= stall_s:
                stalled = True
                proc.kill()
                proc.wait()
                break
            if clock() - began >= max_total_s:
                proc.kill()
                proc.wait()
                print(
                    f"model download: took longer than {max_total_s / 60:.0f} min "
                    f"(at {last / 1e9:.2f} GB); giving up",
                    flush=True,
                )
                return 1
        if not stalled and proc.returncode == 0:
            print(f"model download: complete ({last / 1e9:.2f} GB in the folder)", flush=True)
            return 0
        why = f"no progress for {stall_s:.0f} s" if stalled else f"exit {proc.returncode}"
        print(f"model download: try {n} failed ({why}) at {last / 1e9:.2f} GB", flush=True)
        if n < tries:
            sleep(5 * n)
    print(f"model download: failed {tries} times", flush=True)
    return 1


if __name__ == "__main__":
    if sys.argv[1] == "--once":
        try:
            once(sys.argv[2])
        except Exception as exc:  # the parent prints the summary; this says what went wrong
            print(f"model download: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
            raise SystemExit(1) from exc
    else:
        raise SystemExit(main(sys.argv[1]))
