"""`gpu.py preflight`: a read-only local check before a GPU session (D-062).

It reports, by name and by presence/length only, whether what the session needs is set and
valid; it never prints a value and never contacts RunPod (or anything else on the network).
It runs on the owner's Windows PC and on the Linux server (D-069): free RAM comes from
GlobalMemoryStatusEx on Windows and /proc/meminfo elsewhere, and on Linux the .env file must be
readable by its owner only (mode 600).
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import stat
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from omu.config import Settings
from omu.providers.runpod import plausible_pod_id
from omu.services.gpu_spend import UNKNOWN_FIX

PROXY_URL = re.compile(r"^https://([a-z0-9]+)-8000\.proxy\.runpod\.net/?$")
GPU_SWITCHES = {
    "MUSIC_PROVIDER": ("music_provider", "ace_step"),
    "SEPARATION_PROVIDER": ("separation_provider", "demucs"),
    "STT_PROVIDER": ("stt_provider", "faster_whisper"),
}
MIN_FREE_DISK_GB = 10.0
MIN_FREE_RAM_GB = 1.5

LOADED_MODEL = "acestep-v15-turbo"  # what start.sh makes ACE-Step load (S1 2026-12-12)


@dataclass
class Report:
    ok: list[str] = field(default_factory=list)
    warn: list[str] = field(default_factory=list)
    fail: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"  ok    {x}" for x in self.ok]
        out += [f"  WARN  {x}" for x in self.warn]
        out += [f"  FAIL  {x}" for x in self.fail]
        verdict = "not ready" if self.fail else ("ready, with warnings" if self.warn else "ready")
        return [*out, f"Preflight: {verdict} ({len(self.fail)} fail, {len(self.warn)} warn)."]


def env_names(path: Path) -> list[str]:
    """The variable names in a .env file, in order; values are never read into the result."""
    names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and not line.lstrip().startswith("#"):
            names.append(m.group(1))
    return names


def free_ram_gb(
    platform: str = sys.platform, meminfo: Path = Path("/proc/meminfo")
) -> float | None:
    if platform == "win32":

        class MemStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = MemStatus()
        st.dwLength = ctypes.sizeof(MemStatus)
        kernel32 = getattr(ctypes, "windll").kernel32  # noqa: B009 (windll exists only on Windows; keeps mypy quiet on Linux too)
        if kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return round(float(st.ullAvailPhys) / 1024**3, 1)
        return None
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return round(int(line.split()[1]) / 1024**2, 1)
    except OSError:
        return None
    return None


def file_mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def runpodctl_version() -> tuple[str | None, str | None]:
    """(path, version) of runpodctl on PATH; `runpodctl version` only prints its own version."""
    path = shutil.which("runpodctl")
    if path is None:
        return None, None
    try:
        out = subprocess.run(  # noqa: S603 (a fixed, local command)
            [path, "version"], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return path, None
    m = re.search(r"v?(\d+\.\d+(?:\.\d+)?)", out.stdout + out.stderr)
    return path, m.group(1) if m else None


def preflight(
    settings: Settings,
    env_path: Path,
    *,
    stage: str = "before",
    ram_gb: float | None = None,
    runpodctl: tuple[str | None, str | None] | None = None,
    platform: str = sys.platform,
    unknown_charges: tuple[str, ...] | None = (),
) -> Report:
    """`stage`: "before" (runbook Steps 0-6: GPU switches still mock) or "gpu" (Step 7 on)."""
    r = Report()
    if not env_path.is_file():
        r.fail.append(f".env not found at {env_path}")
    else:
        if platform != "win32":  # NTFS has no such bits; Linux (the server) does
            mode = file_mode(env_path)
            if mode & 0o077:
                r.fail.append(
                    f".env is mode {mode:03o}: other users can read it; run chmod 600 .env"
                )
            else:
                r.ok.append(f".env is mode {mode:03o} (owner only)")
        names = env_names(env_path)
        dups = sorted(n for n, c in Counter(names).items() if c > 1)
        if dups:
            r.fail.append(f"duplicate keys in .env: {', '.join(dups)}")
        else:
            r.ok.append(f".env has {len(names)} keys, no duplicates")

    key = settings.ace_step_api_key.get_secret_value()
    if len(key) >= 32:
        r.ok.append(f"ACE_STEP_API_KEY set, {len(key)} characters (>= 32)")
    elif not key and stage == "before":
        # `session end` empties it and `session start` makes a fresh one (D-117).
        r.warn.append(
            "ACE_STEP_API_KEY not set. That is normal after a one-click session: session end "
            "empties it and session start makes a new one. Only a manual session must set it "
            "by hand first (32 characters or more)"
        )
    else:
        r.fail.append(f"ACE_STEP_API_KEY {'too short' if key else 'not set'} (needs >= 32)")
    if settings.runpod_api_key.get_secret_value():
        r.ok.append("RUNPOD_API_KEY set")
    else:
        r.fail.append("RUNPOD_API_KEY not set")
    pod = settings.runpod_pod_id
    url = settings.ace_step_base_url
    if not pod:
        r.warn.append("RUNPOD_POD_ID not set (expected until the pod exists: runbook Step 1)")
    elif not plausible_pod_id(pod):
        r.fail.append(
            "RUNPOD_POD_ID doesn't look like a pod id (8 to 32 lowercase letters and digits). "
            "Was a placeholder pasted? Copy the id from RunPod's console: with a wrong id the "
            "guard can't watch the pod and pauses for 60 minutes (D-117)"
        )
    else:
        r.ok.append("RUNPOD_POD_ID set")
    if not url:
        r.warn.append("ACE_STEP_BASE_URL not set (set it in Step 1, from the pod id)")
    else:
        m = PROXY_URL.match(url)
        if not m:
            r.fail.append("ACE_STEP_BASE_URL isn't https://<pod-id>-8000.proxy.runpod.net")
        elif pod and m.group(1) != pod:
            r.fail.append("ACE_STEP_BASE_URL's pod id differs from RUNPOD_POD_ID")
        else:
            r.ok.append(
                "ACE_STEP_BASE_URL has the RunPod proxy form" + (" for this pod" if pod else "")
            )

    if (env_path.parent / "data" / "gpu-session.json").exists():
        r.warn.append(
            "A one-click session's progress file exists (data/gpu-session.json). Run gpu.py "
            "session status first: a manual session must not start on top of it (D-117)"
        )

    when = "before Step 7" if stage == "before" else "from Step 7"
    for name, (attr, gpu_value) in GPU_SWITCHES.items():
        value = getattr(settings, attr)
        expected = "mock" if stage == "before" else gpu_value
        if value == expected:
            r.ok.append(f"{name}={value} (as the runbook expects {when})")
        else:
            r.fail.append(f"{name}={value}, but the runbook expects {expected} {when}")
    if settings.llm_provider == "anthropic" and settings.llm_model:
        # "anthropic" is the client type (Anthropic-compatible Messages API, D-051); which company
        # answers is the base URL's host. Workers log the type, so say both plainly here.
        from urllib.parse import urlparse

        host = urlparse(settings.anthropic_base_url or "https://api.anthropic.com").hostname or "?"
        who = (
            "DeepSeek"
            if host.endswith("deepseek.com")
            else "Anthropic"
            if host.endswith("anthropic.com")
            else host
        )
        r.ok.append(
            f"LLM: {who} ({host}) through the Anthropic-compatible client, "
            f"model {settings.llm_model}"
        )
    else:
        r.warn.append(
            "LLM is the mock (LLM_PROVIDER/LLM_MODEL): the first real song needs DeepSeek"
        )
    if settings.worker_max_jobs == 1:
        r.ok.append("WORKER_MAX_JOBS=1")
    else:
        r.warn.append(f"WORKER_MAX_JOBS={settings.worker_max_jobs}; 1 is advised (D-061)")
    if settings.gpu_guard_enabled:
        r.ok.append("GPU_GUARD_ENABLED: this machine's worker guards the pod (idle, budget)")
    else:
        r.fail.append(
            "GPU_GUARD_ENABLED=false: this machine doesn't guard the pod; run GPU sessions from "
            "the server (D-067)"
        )
    r.ok.append(
        f"Idle stop: {max(settings.gpu_idle_stop_minutes, settings.gpu_setup_idle_minutes)} min "
        f"until this session's first song finishes, then {settings.gpu_idle_stop_minutes} min; "
        "never while a song is queued or running (D-115)"
    )
    if settings.gpu_guard_terminate:
        r.ok.append("GPU_GUARD_TERMINATE=true: the guard terminates the pod when it stops it")
    elif not settings.runpod_pod_id:  # session end removes both; session start writes both
        r.ok.append(
            "GPU_GUARD_TERMINATE is off: normal between sessions (session start turns it on)"
        )
    else:
        r.warn.append(
            "GPU_GUARD_TERMINATE is off: the guard only STOPS the pod, and without a network "
            "volume a stopped pod has lost its models; set GPU_GUARD_TERMINATE=true for a "
            "session (D-115)"
        )
    if settings.acestep_dit_model == LOADED_MODEL:
        r.ok.append(f"ACESTEP_DIT_MODEL={LOADED_MODEL}: the model the pod loads (D-168)")
    else:
        r.warn.append(
            f"ACESTEP_DIT_MODEL={settings.acestep_dit_model}, but the pod loads {LOADED_MODEL} "
            "(2B): songs would be labelled with a model that never ran. Set "
            f"ACESTEP_DIT_MODEL={LOADED_MODEL} in .env (D-168)"
        )
    if env_path.is_file() and any(
        line.strip().startswith("GPU_SETUP_SESSION=")
        for line in env_path.read_text(encoding="utf-8").splitlines()
    ):
        r.warn.append(
            "GPU_SETUP_SESSION is no longer used: the setup grace now applies to every session "
            "until its first song (D-115); remove the line from .env"
        )
    if unknown_charges is None:
        r.fail.append(
            "Couldn't read spend from the database, so unknown charges were NOT checked (D-115): "
            "run preflight where OMU's database runs (the server)"
        )
    for charge in unknown_charges or ():
        r.fail.append(
            f"Unknown charge: {charge}. Don't start a pod until it is settled (D-115): "
            f"{UNKNOWN_FIX}"
        )

    path, version = runpodctl if runpodctl is not None else runpodctl_version()
    if path is None:
        r.fail.append("runpodctl not found on PATH (needed for `runpodctl send`)")
    elif version is None:
        r.warn.append(f"runpodctl at {path}, but its version couldn't be read")
    else:
        major = int(version.split(".")[0])
        line = f"runpodctl {version} at {path}"
        (r.ok if major >= 3 else r.warn).append(
            line if major >= 3 else f"{line}: the runbook is written for 3.x"
        )

    for label, folder in (
        ("storage", settings.local_storage_dir),
        ("GPU spool", settings.gpu_spool_dir),
    ):
        probe = folder if folder.exists() else folder.parent
        free = shutil.disk_usage(probe).free / 1024**3 if probe.exists() else None
        if free is None:
            r.warn.append(f"free disk for {label} unknown ({folder})")
        elif free < MIN_FREE_DISK_GB:
            r.fail.append(
                f"only {free:.0f} GB free for {label} ({folder}); keep >= {MIN_FREE_DISK_GB:.0f} GB"
            )
        else:
            r.ok.append(f"{free:.0f} GB free for {label}")

    ram = ram_gb if ram_gb is not None else free_ram_gb(platform)
    if ram is None:
        r.warn.append("free RAM unknown")
    elif ram < MIN_FREE_RAM_GB:
        r.warn.append(
            f"{ram} GB RAM free; close apps until >= {MIN_FREE_RAM_GB} GB "
            "(runbook: GPU session memory budget)"
        )
    else:
        r.ok.append(f"{ram} GB RAM free")
    return r
