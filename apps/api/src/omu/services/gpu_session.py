"""`gpu.py session start | status | end` (D-116, step 5): one command brings a GPU from nothing
to "ready for a song", one command takes it away again, with the owner's confirmation before any
money is spent and a check at every step.

Order of `session start` (docs/gpu-session-design.md, choices 1-6 and the owner's additions):
1. checks: keys present, the guard on, no unknown charge, spend under the ask point, no session
2. offers: each GPU in the owner's list, in order: stock, price with the 90 GB disk, tested or
   not, within the maximum price. Only the RTX 4090 is proposed normally; any other GPU is
   shown as "not tested with OMU" and only used when the owner picks it by number.
3. the owner confirms the GPU and the price and types a money limit for the session.
   NOTHING is created before that.
4. a fresh GPU key into .env (never shown), then the pod is created; at once the pod lines,
   GPU_GUARD_TERMINATE and the session limit go into .env and the worker restarts, so the
   guard watches the pod from its first minute.
5. RUNNING (10 minutes at most), the code to the pod's bootstrap receiver, setup (CUDA check),
   ACE-Step's models (progress and an estimate), health, smoke and a transcription check.
6. the providers switch to the GPU; the API and worker restart; "Ready".
Any failure after the pod exists ends the session (terminate, check it's gone, .env back
exactly as before, checked by line count and hash: D-117).

Every step is saved in the progress file (no secrets), so running a command again after a closed
terminal shows where things stand and continues or ends cleanly. A pod is found again by its
name (`omu-session-...`) even if the terminal closed while it was being created.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import SecretStr

from omu.config import Settings
from omu.providers.runpod import Offer, PodSpec, PodState, RunPodError, plausible_pod_id
from omu.services import env_file, session_state
from omu.services.gpu_control import Outcome
from omu.services.restarts import Restarter
from omu.services.session_state import SessionState

CMD = "~/.local/bin/uv run python scripts/gpu.py"
TESTED = ("NVIDIA GeForce RTX 4090",)  # the only GPU OMU has run on (D-110)
DEFAULT_GPUS = (
    "NVIDIA GeForce RTX 4090",
    "NVIDIA L40S",
    "NVIDIA RTX 6000 Ada Generation",
    "NVIDIA A40",
)
# Data centres that had both RTX 4090s and network volumes on 2026-10-30 (any EU one would do).
DEFAULT_DATA_CENTERS = (
    "EU-RO-1",
    "EU-CZ-1",
    "EU-NL-1",
    "EU-FR-1",
    "EU-SE-1",
    "EUR-IS-1",
    "EUR-IS-3",
    "EUR-NO-1",
)
IMAGE = "runpod/pytorch:1.4.0-cu1281-torch280-ubuntu2404"  # worked on 2026-10-31 (D-110)
START_CMD = (
    "bash",
    "-c",
    'echo "$OMU_BOOTSTRAP" | base64 -d | gunzip > /omu-bootstrap.py'
    " && exec python3 /omu-bootstrap.py",
)
PROVIDERS = ("MUSIC_PROVIDER", "SEPARATION_PROVIDER", "STT_PROVIDER")
GPU_PROVIDERS = {
    "MUSIC_PROVIDER": "ace_step",
    "SEPARATION_PROVIDER": "demucs",
    "STT_PROVIDER": "faster_whisper",
    "VOICE_PROVIDER": "gpu",  # the owner's voice (D-162); "off" between sessions, not "mock"
}
GPU_KEY = "ACE_STEP_API_KEY"  # a fresh value each session, so it's left out of the before/after
# ACE-Step's models as the pod downloads them (D-166): the Hugging Face repo at fetch_models.py's
# revision, 10.09 GB (read 2026-12-12). No XL: ACE-Step doesn't fetch it by default.
ACESTEP_GB = 10.1
DOWNLOADED = 0.98  # this share of ACESTEP_GB on disk: the download is done, ACE-Step is loading


class SessionFailed(Exception):
    """A step failed after the pod exists: the session is ended."""


class Pods(Protocol):
    async def offer(
        self,
        gpu_type_id: str,
        *,
        secure: bool,
        data_center_ids: tuple[str, ...],
        cuda_versions: tuple[str, ...],
        min_download_mbps: int | None,
        min_cuda_version: str | None = None,
    ) -> Offer: ...
    async def create(self, spec: PodSpec) -> PodState: ...
    async def pod(self, pod_id: str) -> PodState: ...
    async def pods(self) -> list[PodState]: ...
    async def terminate(self, pod_id: str) -> None: ...


class Checks(Protocol):
    async def health(self, settings: Settings) -> Outcome: ...
    async def smoke(self, settings: Settings) -> Outcome: ...
    async def transcribe(self, settings: Settings) -> Outcome: ...


@dataclass
class Config:
    env_path: Path
    state_path: Path
    gpus: tuple[str, ...] = DEFAULT_GPUS
    cloud: str = "SECURE"
    data_centers: tuple[str, ...] = DEFAULT_DATA_CENTERS
    max_price: float = 1.00  # per hour, with the disk
    disk_gb: int = 90
    disk_usd_per_gb_month: float = 0.10  # RunPod's container-disk price, 2026-10-29
    # omu-gpu's torch needs CUDA 13.0 or newer (D-110, D-116): a floor. RunPod matches an exact list
    # (`cuda`) exactly, and "13.0" alone found no stock on 2026-12-12; the 10-31 host had 13.2.
    cuda: tuple[str, ...] = ()
    min_cuda: str | None = "13.0"
    min_download_mbps: int = 200
    image: str = IMAGE
    idle_minutes: int | None = None  # --idle N: GPU_IDLE_STOP_MINUTES for this session
    voice: bool = False  # --voice: voice work only, ACE-Step not started on the pod (D-203)
    smoke: bool = True
    # --no-transcribe-check: the transcription check loads Whisper large-v3 into omu-gpu and it
    # stays there (about 4.4 GB in S3, D-203); a session that converts vocals needs that memory.
    transcribe_check: bool = True
    poll_s: float = 10.0
    running_timeout_s: float = 600.0
    # RunPod reports RUNNING as soon as it accepts the pod, before the image is pulled; the
    # receiver's own 15-minute window starts only when it runs, so this wait may be longer.
    receiver_timeout_s: float = 1200.0
    lookup_tries: int = 6  # listing RunPod's pods to find ours by name (about a minute)
    setup_timeout_s: float = 1800.0
    acestep_timeout_s: float = 2700.0
    # No download progress (no more bytes and no more log) for this long: give up. 3 minutes,
    # not 10: S1 (2026-12-12) paid for 10 minutes of a number that couldn't move (D-166).
    stall_s: float = 180.0
    health_timeout_s: float = 300.0
    gone_timeout_s: float = 300.0

    @property
    def disk_per_hr(self) -> float:
        return self.disk_gb * self.disk_usd_per_gb_month / 730


@dataclass
class Deps:
    settings: Settings
    runpod: Pods
    checks: Checks
    restart: Restarter
    pod_http: Callable[[str], httpx.AsyncClient]  # a client for the pod's HTTPS address
    code: Callable[[], bytes]  # the zip of apps/gpu from this server's checkout
    bootstrap: Callable[[], bytes]  # apps/gpu/bootstrap.py
    spend: Callable[[], Awaitable[tuple[float, tuple[str, ...]]]]  # (total, unknown charges)
    song_active: Callable[[], Awaitable[bool]]
    record_end: Callable[[str, datetime], Awaitable[None]]
    # (pod id, created, GPU rate per hour): the pod and its session in the database at creation
    record_created: Callable[[str, datetime, float], Awaitable[None]]
    ask: Callable[[str], str] = input
    say: Callable[[str], None] = print
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    new_key: Callable[[], str] = field(default=lambda: secrets.token_hex(32))


def _usd(x: float) -> str:
    return f"${x:.2f}"


def _rate(x: float) -> str:
    return f"${x:.3f}/h"


# --- choosing a GPU (read-only) ------------------------------------------------------------------


@dataclass(frozen=True)
class Choice:
    offer: Offer
    total_per_hr: float | None  # GPU + disk
    tested: bool
    within_max: bool

    @property
    def usable(self) -> bool:
        return self.offer.available and self.within_max


async def offers(cfg: Config, deps: Deps) -> list[Choice]:
    out = []
    for gpu in cfg.gpus:
        try:
            o = await deps.runpod.offer(
                gpu,
                secure=cfg.cloud == "SECURE",
                data_center_ids=cfg.data_centers,
                cuda_versions=cfg.cuda,
                min_download_mbps=cfg.min_download_mbps,
                min_cuda_version=cfg.min_cuda,
            )
        except RunPodError as exc:
            if exc.kind == "key_refused":
                raise
            o = Offer(gpu, gpu, None, None, None)
        total = o.price_per_hr + cfg.disk_per_hr if o.price_per_hr is not None else None
        out.append(Choice(o, total, gpu in TESTED, total is not None and total <= cfg.max_price))
    return out


def _cuda(cfg: Config) -> str:
    if cfg.cuda:
        return "CUDA " + " or ".join(cfg.cuda)
    return f"CUDA {cfg.min_cuda} or newer" if cfg.min_cuda else "any CUDA"


def choice_lines(cfg: Config, choices: list[Choice]) -> list[str]:
    cloud = "Secure Cloud" if cfg.cloud == "SECURE" else "Community Cloud"
    lines = [
        f"GPUs in your order ({cloud}, {_cuda(cfg)}, "
        f"{cfg.disk_gb} GB disk, at most {_rate(cfg.max_price)}):"
    ]
    for i, c in enumerate(choices, 1):
        stock = c.offer.stock if c.offer.available else "none in stock"
        price = _rate(c.total_per_hr) if c.total_per_hr is not None else "price unknown"
        tested = "tested with OMU" if c.tested else "NOT TESTED WITH OMU"
        over = "" if c.within_max or c.total_per_hr is None else ", over your maximum"
        lines.append(f"  {i}. {c.offer.name}: {stock}, {price}{over}, {tested}")
    return lines


async def check(cfg: Config, deps: Deps) -> int:
    """`session start --check`: read-only, creates nothing, costs nothing."""
    choices = await offers(cfg, deps)
    for line in choice_lines(cfg, choices):
        deps.say(line)
    first = next((c for c in choices if c.tested and c.usable), None)
    if first:
        deps.say(f"The RTX 4090 is available now. To start: {CMD} session start")
    else:
        deps.say("No tested GPU is available right now. Check again later with the same command.")
    return 0


# --- start ----------------------------------------------------------------------------------------


def _preflight(deps: Deps) -> list[str]:
    s = deps.settings
    problems = []
    if not s.runpod_api_key.get_secret_value():
        problems.append("RUNPOD_API_KEY is not set in .env.")
    if not s.gpu_guard_enabled:
        problems.append("GPU_GUARD_ENABLED is false here: start GPU sessions on the server.")
    if s.runpod_pod_id:
        problems.append(
            f"RUNPOD_POD_ID is already set in .env: a pod is in use. Run {CMD} session status."
        )
    return problems


async def start(cfg: Config, deps: Deps) -> int:
    lock = cfg.state_path.with_name("gpu-session.lock")
    if not _take_lock(lock, deps):
        return 1
    try:
        return await _start(cfg, deps)
    finally:
        lock.unlink(missing_ok=True)


def _take_lock(lock: Path, deps: Deps) -> bool:
    """Two `session start` at once could create two pods. A lock older than 2 hours is stale."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        age = time.time() - lock.stat().st_mtime
        if age < 2 * 3600:
            deps.say("Another 'session start' is running (or was cut off less than 2 hours ago).")
            deps.say(f"Look at it first: {CMD} session status")
            deps.say(f"If none is running, remove the lock: rm {lock}")
            return False
        lock.unlink(missing_ok=True)
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(str(os.getpid()))
    return True


async def _start(cfg: Config, deps: Deps) -> int:
    state = session_state.load(cfg.state_path)
    if state is not None and state.step != "ended":
        return await _resume(cfg, deps, state)
    if problems := _preflight(deps):
        for p in problems:
            deps.say(p)
        return 1
    spent, unknown = await deps.spend()
    if unknown:
        for u in unknown:
            deps.say(f"Unknown charge: {u}")
        deps.say(f"Settle it first (see {CMD} preflight), then run this again.")
        return 1
    s = deps.settings
    if spent >= s.spend_ask_usd:
        deps.say(f"{_usd(spent)} spent has reached your ask point ({_usd(s.spend_ask_usd)}).")
        deps.say("Not starting. Raise SPEND_ASK_USD in .env if you decide to go on.")
        return 1
    orphans = await _orphans(deps, None)
    if orphans is None:
        deps.say("Could not ask RunPod for leftover pods. Try again in a minute.")
        deps.say(NO_PROTECTION)
        return 1
    if orphans:
        deps.say(f"A pod from an earlier session still exists: {', '.join(orphans)}.")
        deps.say(f"End it first: {CMD} session end")
        return 1

    choices = await offers(cfg, deps)
    for line in choice_lines(cfg, choices):
        deps.say(line)
    picked = _pick(cfg, deps, choices)
    if picked is None:
        return 1
    limit = _ask_limit(deps, picked, spent)
    if limit is None:
        return 1
    longest = s.gpu_max_session_minutes + s.gpu_session_cap_grace_minutes
    worst = (picked.total_per_hr or 0) * longest / 60
    deps.say(
        f"{picked.offer.name} at {_rate(picked.total_per_hr or 0)}. Your limit: {_usd(limit)} "
        f"(the guard ends the session there). Without a limit, {longest // 60} h "
        f"{longest % 60} min would cost about {_usd(worst)}. "
        f"Spent so far: {_usd(spent)} of {_usd(s.spend_cap_usd)}."
    )
    if deps.ask("Type 'start' to create the pod and start paying: ").strip() != "start":
        deps.say("Not started. Nothing was created.")
        return 1
    # Asked again right before paying: RunPod may have dropped while the owner chose (D-141).
    if (problem := await _runpod_unreachable(deps)) is not None:
        deps.say(f"RunPod: {problem}")
        deps.say(NO_PROTECTION)
        deps.say("Not started. Nothing was created.")
        return 1

    now = deps.now()
    sid = now.strftime("%Y%m%d-%H%M%S")
    state = SessionState(
        session_id=sid,
        step="chosen",
        pod_name=f"omu-session-{sid}",
        gpu_type_id=picked.offer.gpu_type_id,
        gpu_name=picked.offer.name,
        cloud=cfg.cloud,
        price_per_hr=round(picked.total_per_hr or 0, 4),
        limit_usd=limit,
        created_at=now.isoformat(),
        mode="voice" if cfg.voice else "full",
    )
    state.env_lines, state.env_sha256 = env_file.fingerprint(cfg.env_path, blank=(GPU_KEY,))
    state.env_names = env_file.names(cfg.env_path)
    state.env_idle = env_file.read(cfg.env_path, "GPU_IDLE_STOP_MINUTES")
    state.note(
        f"confirmed {state.gpu_name} at {_rate(state.price_per_hr)}, limit {_usd(limit)}"
        + (", voice mode (no ACE-Step)" if cfg.voice else "")
    )
    session_state.save(cfg.state_path, state)
    return await _run(cfg, deps, state)


def _pick(cfg: Config, deps: Deps, choices: list[Choice]) -> Choice | None:
    tested = next((c for c in choices if c.tested and c.usable), None)
    if tested is not None:
        return tested
    first_tested = next((c for c in choices if c.tested), None)
    if first_tested and first_tested.offer.available and not first_tested.within_max:
        deps.say(
            f"The {first_tested.offer.name} costs {_rate(first_tested.total_per_hr or 0)}, over "
            f"your maximum of {_rate(cfg.max_price)}. Not starting it."
        )
    others = [(i, c) for i, c in enumerate(choices, 1) if not c.tested and c.usable]
    if not others:
        deps.say(
            f"No GPU is available within your maximum. Check later: {CMD} session start --check"
        )
        return None
    deps.say("The RTX 4090 is not available. These GPUs are NOT TESTED WITH OMU:")
    for i, c in others:
        deps.say(f"  {i}. {c.offer.name} at {_rate(c.total_per_hr or 0)}")
    answer = deps.ask("Type the number of one to try it anyway, or press Enter to stop: ").strip()
    pick = next((c for i, c in others if str(i) == answer), None)
    if pick is None:
        deps.say("Stopped. Nothing was created.")
        return None
    deps.say(f"You chose {pick.offer.name}, which OMU has never run on. Watch the CUDA check.")
    return pick


def _ask_limit(deps: Deps, picked: Choice, spent: float) -> float | None:
    room = deps.settings.spend_cap_usd - spent
    rate = picked.total_per_hr or 0
    answer = (
        deps.ask(
            f"Your money limit for this session in dollars (1 hour is about {_usd(rate)}; "
            f"at most {_usd(room)} is left under your cap): "
        )
        .strip()
        .lstrip("$")
    )
    try:
        limit = round(float(answer), 2)
    except ValueError:
        deps.say("That is not an amount. Not started. Nothing was created.")
        return None
    if not 0 < limit <= room:
        deps.say(f"The limit must be more than $0 and at most {_usd(room)}. Not started.")
        return None
    if limit < rate * 0.5:
        deps.say(f"{_usd(limit)} buys less than 30 minutes: not enough to get ready. Not started.")
        return None
    return limit


def _session_settings(deps: Deps, state: SessionState, key: str) -> Settings:
    return deps.settings.model_copy(
        update={
            "runpod_pod_id": state.pod_id or "",
            "ace_step_base_url": _url(state),
            "ace_step_api_key": SecretStr(key),
        }
    )


def _url(state: SessionState) -> str:
    return f"https://{state.pod_id}-8000.proxy.runpod.net"


def _bootstrap_blob(deps: Deps) -> str:
    return base64.b64encode(gzip.compress(deps.bootstrap())).decode()


async def _run(cfg: Config, deps: Deps, state: SessionState) -> int:
    """From the confirmed choice to Ready. Any failure once a pod exists ends the session."""
    try:
        if state.step == "chosen":
            await _create(cfg, deps, state)
        if state.pod_id is None:
            return 1
        key = env_file.read(cfg.env_path, "ACE_STEP_API_KEY") or ""
        settings = _session_settings(deps, state, key)
        if state.step == "created":
            await _wait_running(cfg, deps, state)
        if state.step == "running":
            await _send_code(cfg, deps, state, key)
        if state.step in ("code_sent", "setup"):
            await _follow_bootstrap(cfg, deps, state, key, settings)
        if state.step == "acestep":
            await _check(cfg, deps, state, settings)
        if state.step == "checked":
            _switch(cfg, deps, state)
    except SessionFailed as exc:
        deps.say(f"Problem: {exc}")
        deps.say("Ending the session so it doesn't keep costing money.")
        await end(cfg, deps, force=True, reason=str(exc))
        return 1
    except RunPodError as exc:
        deps.say(f"RunPod: {exc}")
        if state.pod_id:
            deps.say("Ending the session so it doesn't keep costing money.")
            await end(cfg, deps, force=True, reason=str(exc))
        return 1
    except Exception as exc:  # anything unexpected: never leave a pod running unattended
        deps.say(f"Unexpected error: {type(exc).__name__}: {str(exc)[:200]}")
        if state.pod_id:
            deps.say("Ending the session so it doesn't keep costing money.")
            await end(cfg, deps, force=True, reason=f"{type(exc).__name__}")
        else:
            deps.say(f"Where things stand: {CMD} session status")
        return 1
    if state.mode == "voice":
        deps.say(
            f"Ready for voice work: {state.gpu_name} at {_rate(state.price_per_hr)}, limit "
            f"{_usd(state.limit_usd)}. Voice mode: no ACE-Step, so no songs in this session. "
            f"When you are done: {CMD} session end"
        )
        return 0
    deps.say(
        f"Ready: {state.gpu_name} at {_rate(state.price_per_hr)}, limit {_usd(state.limit_usd)}. "
        "Make your songs in the browser. The GPU ends itself after the idle time, at 3 hours or "
        f"at your limit. When you are done: {CMD} session end"
    )
    return 0


async def _create(cfg: Config, deps: Deps, state: SessionState) -> None:
    key = deps.new_key()
    owners_key = env_file.read(cfg.env_path, GPU_KEY)  # back in place if nothing gets created
    state.written_sha256 = hashlib.sha256(key.encode()).hexdigest()
    state.step = "creating"
    session_state.save(cfg.state_path, state)  # first: a crash here must not orphan the key
    env_file.update(cfg.env_path, {GPU_KEY: key})  # before the pod, never shown
    spec = PodSpec(
        name=state.pod_name,
        gpu_type_id=state.gpu_type_id,
        cloud_type=state.cloud,
        data_center_ids=cfg.data_centers,
        image=cfg.image,
        container_disk_gb=cfg.disk_gb,
        cuda_versions=cfg.cuda,
        min_cuda_version=cfg.min_cuda,
        min_download_mbps=cfg.min_download_mbps,
        env={
            "OMU_GPU_API_KEY": key,
            "OMU_BOOTSTRAP": _bootstrap_blob(deps),
            **({"OMU_GPU_MODE": "voice"} if state.mode == "voice" else {}),
        },
        start_cmd=START_CMD,
    )
    deps.say(f"Creating the pod ({state.gpu_name})...")
    try:
        pod = await deps.runpod.create(spec)
    except RunPodError as exc:
        # Maybe nothing exists; maybe RunPod created it and the answer got lost. Look by name.
        verdict, found = await _find(cfg, deps, state.pod_name)
        if verdict == "unknown":
            state.note(f"create unclear: {exc}")
            session_state.save(cfg.state_path, state)
            deps.say(f"RunPod: {exc}")
            deps.say("RunPod didn't answer clearly, so a pod may exist and cost money.")
            deps.say(f"In a minute, run: {CMD} session status   (it looks for the pod by name)")
            return
        if found is None:
            env_file.update(cfg.env_path, {GPU_KEY: owners_key})
            state.step = "ended"
            state.note(f"create refused: {exc}")
            session_state.save(cfg.state_path, state)
            session_state.clear(cfg.state_path)
            deps.say(f"RunPod did not create the pod: {exc}")
            deps.say(
                f"Nothing was created and nothing costs money. Check: {CMD} session start --check"
            )
            return
        pod = found
    await _adopt(cfg, deps, state, pod)


async def _adopt(cfg: Config, deps: Deps, state: SessionState, pod: PodState) -> None:
    """The pod exists: save its id at once, then make the guard watch it."""
    state.pod_id = pod.pod_id
    state.data_center = pod.data_center
    state.step = "created"
    state.note(f"pod {pod.pod_id} created")
    session_state.save(cfg.state_path, state)
    # Counted from now, even if the pod fails before the guard's first check (S1, D-168). The
    # guard counts the GPU rate; the disk is counted with the pod's life.
    rate = pod.cost_per_hr if pod.cost_per_hr is not None else state.price_per_hr - cfg.disk_per_hr
    try:
        await deps.record_created(pod.pod_id, pod.created_at or deps.now(), max(rate, 0.0))
    except Exception as exc:  # a database hiccup must not leave a paid pod unwatched
        deps.say(
            f"Could not record the pod in the database ({type(exc).__name__}); the guard records "
            "it at its first check."
        )
    await _guard(cfg, deps, state, pod)
    deps.say(f"Pod {pod.pod_id} created. The guard is watching it.")


def _guard_limit(cfg: Config, deps: Deps, state: SessionState) -> float:
    """The guard counts RunPod's GPU rate, without the disk; the owner's limit includes the disk.
    Lower the guard's limit by the disk's cost over the longest session, so it acts in time."""
    s = deps.settings
    hours = (s.gpu_max_session_minutes + s.gpu_session_cap_grace_minutes) / 60
    return max(round(state.limit_usd - cfg.disk_per_hr * hours, 2), 0.01)


async def _guard(cfg: Config, deps: Deps, state: SessionState, pod: PodState | None) -> None:
    """Write the pod lines, GPU_GUARD_TERMINATE and the limit, restart the worker, and check the
    price. Safe to repeat: a resumed session does it again, in case the terminal closed between
    saving the pod's id and this."""
    assert state.pod_id
    lines: dict[str, str | None] = {
        "RUNPOD_POD_ID": state.pod_id,
        "ACE_STEP_BASE_URL": _url(state),
        "GPU_GUARD_TERMINATE": "true",
        "GPU_SESSION_LIMIT_USD": f"{_guard_limit(cfg, deps, state):.2f}",
    }
    if cfg.idle_minutes:
        lines["GPU_IDLE_STOP_MINUTES"] = str(cfg.idle_minutes)
    env_file.update(cfg.env_path, lines)
    ok, msg = deps.restart("worker")
    if not ok:
        raise SessionFailed(f"the worker did not restart, so nothing guards the pod: {msg}")
    rate = pod.cost_per_hr if pod is not None else None
    if rate is None:
        rate = (await deps.runpod.pod(state.pod_id)).cost_per_hr
    if rate is None:
        raise SessionFailed("RunPod reports no price for the pod, so the guard can't count it")
    if rate + cfg.disk_per_hr > cfg.max_price + 1e-6:
        raise SessionFailed(f"RunPod charges {_rate(rate + cfg.disk_per_hr)}, over your maximum")


async def _find(cfg: Config, deps: Deps, name: str) -> tuple[str, PodState | None]:
    """Look for our pod by name: ("found", pod), ("none", None) only after three successful
    listings without it (a new pod can take a moment to appear), or ("unknown", None) when
    RunPod couldn't be asked. "Unknown" must never be treated as "nothing exists"."""
    clean = 0
    for attempt in range(cfg.lookup_tries):
        try:
            pods = await deps.runpod.pods()
        except RunPodError:
            pods = None
        if pods is not None:
            hit = next((p for p in pods if p.name == name and p.status != "TERMINATED"), None)
            if hit is not None:
                return "found", hit
            clean += 1
            if clean >= 3:
                return "none", None
        if attempt < cfg.lookup_tries - 1:
            await deps.sleep(cfg.poll_s)
    return "unknown", None


NO_PROTECTION = (
    "Not creating a pod while RunPod can't be reached: the guard couldn't protect it "
    "(it couldn't see, stop or terminate it). Fix the connection first (DNS: `getent hosts "
    "api.runpod.io`), then run this again."
)


async def _runpod_unreachable(deps: Deps) -> str | None:
    """None when RunPod's pod API answers (the guard's own path), else what went wrong."""
    try:
        await deps.runpod.pods()
    except RunPodError as exc:
        return str(exc)
    return None


async def _orphans(deps: Deps, keep: str | None) -> list[str] | None:
    """Session pods other than `keep`; None when RunPod couldn't be asked."""
    try:
        pods = await deps.runpod.pods()
    except RunPodError:
        return None
    return [
        p.pod_id
        for p in pods
        if (p.name or "").startswith("omu-session-")
        and p.status != "TERMINATED"
        and p.pod_id != keep
    ]


async def _wait_running(cfg: Config, deps: Deps, state: SessionState) -> None:
    assert state.pod_id
    deps.say("Waiting for RunPod to start the pod (at most 10 minutes)...")
    waited = 0.0
    while True:
        pod = await deps.runpod.pod(state.pod_id)
        if pod.running:
            break
        if waited >= cfg.running_timeout_s:
            raise SessionFailed(
                f"the pod was not running after {cfg.running_timeout_s / 60:.0f} minutes"
            )
        await deps.sleep(cfg.poll_s)
        waited += cfg.poll_s
    state.step = "running"
    state.note("pod running")
    session_state.save(cfg.state_path, state)
    deps.say("The pod is running.")


async def _send_code(cfg: Config, deps: Deps, state: SessionState, key: str) -> None:
    code = deps.code()
    sha = hashlib.sha256(code).hexdigest()
    auth = {"Authorization": f"Bearer {key}"}
    deps.say("Sending OMU's GPU code to the pod (it may first download its image)...")
    waited = 0.0
    async with deps.pod_http(_url(state)) as http:
        while True:
            try:
                r = await http.put(
                    "/bootstrap/code", content=code, headers=auth | {"X-Sha256": sha}
                )
                if r.status_code == 200:
                    break
                if r.status_code == 409:  # it already has the code (a resumed session)
                    break
                if r.status_code in (400, 401, 410, 413):
                    raise SessionFailed(f"the pod refused the code ({r.status_code}): {_detail(r)}")
            except httpx.HTTPError:
                pass  # the proxy answers only once the receiver is up
            if waited >= cfg.receiver_timeout_s:
                raise SessionFailed(
                    "the pod did not take the code within "
                    f"{cfg.receiver_timeout_s / 60:.0f} minutes"
                )
            await deps.sleep(cfg.poll_s)
            waited += cfg.poll_s
    state.step = "code_sent"
    state.note("code sent")
    session_state.save(cfg.state_path, state)
    deps.say("The pod has the code. Setup is running.")


def _detail(r: httpx.Response) -> str:
    try:
        return str(r.json().get("detail", ""))[:200]
    except ValueError:
        return r.text[:200]


async def _follow_bootstrap(
    cfg: Config, deps: Deps, state: SessionState, key: str, settings: Settings
) -> None:
    """Setup, then ACE-Step's models, with progress, until the receiver hands port 8000 to the
    GPU service. When the receiver no longer answers (the hand-over happened between two polls,
    or while the terminal was closed), a healthy GPU service means it is done."""
    auth = {"Authorization": f"Bearer {key}"}
    waited = since_growth = since_handover = 0.0
    last_gb = -1.0
    last_log = 0
    last_tail: list[str] = []
    last_line = ""
    last_phase: str | None = None
    async with deps.pod_http(_url(state)) as http:
        while True:
            st: dict[str, Any] | None = None
            try:
                r = await http.get("/bootstrap/status", headers=auth)
                if r.status_code == 200:
                    st = r.json()
            except (httpx.HTTPError, ValueError):
                st = None
            if st is None:
                if await _healthy(deps, settings):
                    break
            else:
                phase = st.get("phase")
                last_phase = phase
                if phase == "failed":
                    raise SessionFailed(_failure(st))
                if phase == "expired":
                    raise SessionFailed("the pod stopped itself: it got no code in time")
                if phase in ("acestep", "handover") and state.step == "code_sent":
                    state.step = "setup"
                    state.note("setup done")
                    session_state.save(cfg.state_path, state)
                    deps.say(
                        "Setup done (CUDA check passed). Voice mode: ACE-Step is not started."
                        if state.mode == "voice"
                        else "Setup done (CUDA check passed). ACE-Step is downloading its models."
                    )
                    waited = since_growth = 0.0
                if phase in ("handover", "done"):
                    if await _healthy(deps, settings):
                        break
                gb = float(st.get("acestep_gb") or 0)
                log_bytes = int(st.get("acestep_log_bytes") or 0)
                if gb > last_gb + 0.01 or log_bytes > last_log:
                    since_growth = 0.0
                last_gb, last_log = max(gb, last_gb), max(log_bytes, last_log)
                last_tail = st.get("acestep_tail") or last_tail
                line = _progress(phase, gb, waited, st.get("newest"))
                if line != last_line:
                    deps.say(line)
                    last_line = line
            in_setup = state.step == "code_sent"
            if last_phase in ("handover", "done"):
                if since_handover >= cfg.health_timeout_s:
                    raise SessionFailed("the GPU service did not come up after ACE-Step loaded")
            elif waited >= (cfg.setup_timeout_s if in_setup else cfg.acestep_timeout_s):
                raise SessionFailed(f"{'setup' if in_setup else 'ACE-Step'} took too long")
            elif (
                last_phase == "acestep"
                and state.mode != "voice"  # nothing is downloaded in voice mode
                and last_gb < ACESTEP_GB * DOWNLOADED
                and since_growth >= cfg.stall_s
            ):
                log = " | ".join(last_tail[-3:]) or "nothing logged"
                raise SessionFailed(
                    f"the model download stopped at {max(last_gb, 0):.1f} of {ACESTEP_GB:.1f} GB "
                    f"(no progress for {cfg.stall_s / 60:.0f} min); last log lines: {log}"
                )
            await deps.sleep(cfg.poll_s)
            waited += cfg.poll_s
            since_growth += cfg.poll_s
            if last_phase in ("handover", "done"):
                since_handover += cfg.poll_s
    state.step = "acestep"
    voice_only = state.mode == "voice"
    state.note("GPU service up (voice mode)" if voice_only else "ACE-Step loaded; GPU service up")
    session_state.save(cfg.state_path, state)
    deps.say(
        "The GPU service is up in voice mode (no ACE-Step)."
        if voice_only
        else "ACE-Step has loaded its models and the GPU service is up."
    )


def _failure(st: dict[str, Any]) -> str:
    """The pod's own reason: what failed, its exit code, and every log line it sent (its last 20,
    keys blanked on the pod). S1 retry, 2026-12-12, showed only 'ACE-Step did not start:'."""
    what = str(st.get("detail") or "setup failed")
    if st.get("exit_code") is not None:
        what += f" (exit {st['exit_code']})"
    lines = [str(x) for x in st.get("log_tail") or [] if str(x).strip()]
    if not lines:
        return f"{what}; the pod sent no log lines"
    head = f"{what}. The pod's last {len(lines)} log line{'s' if len(lines) != 1 else ''}:"
    return head + "\n" + "\n".join(f"    {x}" for x in lines)


async def _healthy(deps: Deps, settings: Settings) -> bool:
    try:
        return (await deps.checks.health(settings)).code == 0
    except Exception:  # still starting, or the proxy has nothing yet
        return False


def _progress(
    phase: str | None, gb: float, waited: float, newest: dict[str, Any] | None = None
) -> str:
    minutes = int(waited // 60)
    if phase == "setup":
        return f"  setup running ({minutes} min)"
    if phase == "acestep":
        if gb >= ACESTEP_GB * DOWNLOADED:
            return (
                f"  ACE-Step models downloaded ({ACESTEP_GB:.1f} GB); loading them ({minutes} min)"
            )
        left = ""
        if gb > 0.5 and waited > 60:
            speed = gb / waited  # GB per second, from the start of the download
            remaining = max(ACESTEP_GB - gb, 0) / speed if speed > 0 else 0
            left = f", about {max(int(remaining // 60), 1)} min left"
        now = ""
        if isinstance(newest, dict) and newest.get("name"):
            now = f"; now {newest['name']} ({float(newest.get('gb') or 0):.2f} GB so far)"
        return f"  ACE-Step models: {gb:.1f} of {ACESTEP_GB:.1f} GB{left}{now}"
    return f"  {phase} ({minutes} min)"


async def _check(cfg: Config, deps: Deps, state: SessionState, settings: Settings) -> None:
    waited = 0.0
    while True:
        try:
            out = await deps.checks.health(settings)
        except Exception as exc:  # the service may still be starting
            out = Outcome(1, [f"{type(exc).__name__}"])
        if out.code == 0:
            break
        if waited >= cfg.health_timeout_s:
            raise SessionFailed(f"the GPU service is not healthy: {' '.join(out.lines)[:200]}")
        await deps.sleep(cfg.poll_s)
        waited += cfg.poll_s
    deps.say("Health check passed.")
    if state.mode == "voice":
        # No song can be made without ACE-Step, and the transcription check would load Whisper
        # large-v3 into omu-gpu and keep it there (about 4.4 GB in S3): both are skipped.
        deps.say("Voice mode: the smoke test and the transcription check are skipped.")
    elif cfg.smoke:
        checks = [("Smoke test", deps.checks.smoke)]
        if cfg.transcribe_check:
            checks.append(("Transcription check", deps.checks.transcribe))
        else:
            deps.say("The transcription check is skipped (Whisper stays unloaded).")
        for name, run in checks:
            try:
                out = await run(settings)
            except Exception as exc:
                raise SessionFailed(
                    f"{name} failed: {type(exc).__name__}: {str(exc)[:200]}"
                ) from None
            if out.code != 0:
                raise SessionFailed(f"{name} failed: {' '.join(out.lines)[:200]}")
            deps.say(f"{name} passed.")
    state.step = "checked"
    state.note("checks passed")
    session_state.save(cfg.state_path, state)


def _switch(cfg: Config, deps: Deps, state: SessionState) -> None:
    # Voice mode switches the voice only: songs stay on their between-session providers, so the
    # app can't send a song to a pod that has no ACE-Step (D-203).
    lines: dict[str, str | None] = (
        {"VOICE_PROVIDER": "gpu"} if state.mode == "voice" else dict(GPU_PROVIDERS)
    )
    env_file.update(cfg.env_path, lines)
    for unit in ("worker", "api"):
        ok, msg = deps.restart(unit)
        if not ok:
            raise SessionFailed(f"{msg}: the switch to the GPU didn't take")
    state.step = "ready"
    state.note("providers on the GPU")
    session_state.save(cfg.state_path, state)


async def _resume(cfg: Config, deps: Deps, state: SessionState) -> int:
    deps.say(f"A session is in progress: {state.gpu_name}, step '{state.step}'.")
    if _another_pod_in_env(cfg, state):
        deps.say(".env's RUNPOD_POD_ID is another pod, so this looks like a manual session.")
        deps.say(f"Nothing was changed. To clear the old session's record: {CMD} session end")
        return 1
    if state.step in ("ending",):
        deps.say(f"It was being ended. Finish that: {CMD} session end")
        return 1
    if state.pod_id:
        where, _ = await _where(deps, state.pod_id)
        if where == "gone" or (where == "stopped" and state.at_least("running")):
            deps.say(_NOT_RUNNING[where])
            deps.say(f"Put .env back: {CMD} session end")
            return 1
        if where == "unknown":  # no answer is no reason to end a paid session: change nothing
            deps.say(f"RunPod can't be asked right now. Try again: {CMD} session status")
            return 1
    if state.step == "ready":
        if cfg.idle_minutes:
            deps.say("The session is already ready, so --idle changes nothing now.")
        deps.say(f"It is ready. To see it: {CMD} session status. To end it: {CMD} session end")
        return 0
    if state.step == "chosen":
        session_state.clear(cfg.state_path)
        deps.say(f"Nothing was created yet. Run {CMD} session start to choose again.")
        return 1
    if state.step == "creating":
        verdict, found = await _find(cfg, deps, state.pod_name)
        if verdict == "unknown":
            deps.say("RunPod can't be asked right now, so a pod may exist. Try again in a minute.")
            return 1
        if found is None:
            env_file.update(cfg.env_path, _key_back(cfg, state))
            session_state.clear(cfg.state_path)
            deps.say(f"No pod was created. Run {CMD} session start to try again.")
            return 1
        deps.say(f"Found the pod by its name: {found.pod_id}. Continuing.")
        try:
            await _adopt(cfg, deps, state, found)
        except SessionFailed as exc:
            deps.say(f"Problem: {exc}")
            await end(cfg, deps, force=True, reason=str(exc))
            return 1
    else:
        deps.say("Continuing from there.")
        try:  # the terminal may have closed before the guard was armed: arm it again
            await _guard(cfg, deps, state, None)
        except (SessionFailed, RunPodError) as exc:
            deps.say(f"Problem: {exc}")
            await end(cfg, deps, force=True, reason=str(exc))
            return 1
    return await _run(cfg, deps, state)


# --- status ---------------------------------------------------------------------------------------

_NOT_RUNNING = {
    "gone": (
        "The pod is gone: the guard terminated it, or it was terminated in RunPod. "
        "It costs nothing more, and songs can't run."
    ),
    "stopped": (
        "The pod isn't running, so songs can't run. The guard terminates a stopped pod at its "
        "next check."
    ),
}


async def _where(deps: Deps, pod_id: str | None) -> tuple[str, str]:
    """(running | stopped | gone | unknown, what to print). Only a clear answer from RunPod counts
    as gone: "couldn't ask" is never treated as "nothing there"."""
    if pod_id is None:
        return "unknown", "no pod id yet"
    try:
        pod = await deps.runpod.pod(pod_id)
    except RunPodError as exc:
        if exc.kind == "no_pod":
            return "gone", "gone (RunPod has no such pod)"
        return "unknown", str(exc)
    if pod.status == "TERMINATED":
        return "gone", "gone (TERMINATED)"
    if pod.status == "UNKNOWN":
        return "unknown", "RunPod's answer has no status"
    return ("running" if pod.running else "stopped"), pod.status


async def status(cfg: Config, deps: Deps) -> int:
    state = session_state.load(cfg.state_path)
    orphans = await _orphans(deps, state.pod_id if state else None)
    if orphans is None:
        deps.say("Could not ask RunPod about its pods right now.")
    if state is None:
        deps.say("No GPU session.")
        if orphans:
            deps.say(
                f"But a session pod still exists: {', '.join(orphans)}. End it: {CMD} session end"
            )
        else:
            deps.say(f"To see what is available: {CMD} session start --check")
        return 0
    deps.say(
        f"Session {state.session_id}: {state.gpu_name} at {_rate(state.price_per_hr)}, "
        f"limit {_usd(state.limit_usd)}, step '{state.step}'."
    )
    where = "unknown"
    if state.pod_id:
        where, detail = await _where(deps, state.pod_id)
        deps.say(f"Pod {state.pod_id}: {detail}.")
    for line in state.history[-3:]:
        deps.say(f"  {line}")
    nxt = {
        "ready": f"Make songs, then: {CMD} session end",
        "ending": f"Finish ending it: {CMD} session end",
    }.get(state.step, f"Continue: {CMD} session start   or stop: {CMD} session end")
    ending = state.step == "ending"
    if not ending and (where == "gone" or (where == "stopped" and state.at_least("running"))):
        deps.say(_NOT_RUNNING[where])
        nxt = f"Put .env back: {CMD} session end"
    elif state.pod_id and where == "unknown" and not ending:
        nxt = f"RunPod can't be asked right now. Try again in a minute: {CMD} session status"
    deps.say(f"Next: {nxt}")
    if orphans:
        deps.say(
            f"Also a pod not in this session: {', '.join(orphans)}. {CMD} session end ends it too."
        )
    return 0


# --- end ------------------------------------------------------------------------------------------


def _another_pod_in_env(cfg: Config, state: SessionState) -> bool:
    """A progress file for one pod while .env names another: a stale record and a manual session."""
    in_env = env_file.read(cfg.env_path, "RUNPOD_POD_ID") or ""
    return bool(state.pod_id and in_env and in_env != state.pod_id)


async def _end_stale(cfg: Config, deps: Deps, state: SessionState) -> int:
    """The old session's pod is ended and its record cleared. .env and the other pod stay as they
    are: they belong to a manual session, whose key and pod lines the owner manages (D-117)."""
    assert state.pod_id
    where, detail = await _where(deps, state.pod_id)
    if where == "unknown":
        deps.say(f"Could not check the old session's pod {state.pod_id}: {detail}.")
        deps.say(f"Nothing was changed. Try again: {CMD} session end")
        return 1
    if where == "gone":
        await deps.record_end(state.pod_id, deps.now())  # or its open record would keep accruing
    elif not await _terminate(cfg, deps, state.pod_id):
        deps.say(f"Pod {state.pod_id} is still listed by RunPod, and NOTHING watches it.")
        deps.say("Terminate it in the RunPod console now (Pods > the pod > Terminate),")
        deps.say(f"then run again: {CMD} session end")
        return 1
    session_state.clear(cfg.state_path)
    deps.say(f"The old session's pod {state.pod_id} is gone, and its record is cleared.")
    deps.say(".env's RUNPOD_POD_ID is another pod, so .env and that pod were left alone.")
    return 0


async def _others(deps: Deps, ended: list[str]) -> list[str] | None:
    """Pods on the account that are still alive after an end: a mistyped RUNPOD_POD_ID answers
    404 like a terminated pod, so only the account's list can show the real one is still running.
    None when RunPod couldn't be asked."""
    try:
        pods = await deps.runpod.pods()
    except RunPodError:
        return None
    return [
        f"{p.pod_id} ({p.status})"
        for p in pods
        if p.status != "TERMINATED" and p.pod_id not in ended
    ]


async def end(cfg: Config, deps: Deps, force: bool = False, reason: str | None = None) -> int:
    state = session_state.load(cfg.state_path)
    in_env = env_file.read(cfg.env_path, "RUNPOD_POD_ID") or ""  # empty between sessions
    from_runpod = state is not None and in_env == state.pod_id  # RunPod's own id is never refused
    if in_env and not plausible_pod_id(in_env) and not from_runpod:
        deps.say("RUNPOD_POD_ID in .env doesn't look like a pod id, so OMU can't tell which pod")
        deps.say("to end. Nothing was changed, and a pod may still be running. Correct the id in")
        deps.say(f".env (RunPod's console shows it), then run again: {CMD} session end")
        return 1
    if state is not None and _another_pod_in_env(cfg, state):
        return await _end_stale(cfg, deps, state)
    keep = state.pod_id if state else None
    found = await _orphans(deps, keep)
    if found is None and keep is None and not in_env:
        deps.say("Could not ask RunPod whether a session pod exists. Try again in a minute:")
        deps.say(f"{CMD} session end")
        return 1
    orphans = found or []
    if state is not None and state.step == "creating" and not state.pod_id:
        verdict, pod = await _find(cfg, deps, state.pod_name)
        if verdict == "unknown":
            deps.say(
                f"Could not ask RunPod about the pod being created. Try again: {CMD} session end"
            )
            return 1
        if pod is not None:  # saved at once: a second end must still know this pod
            state.pod_id = keep = pod.pod_id
            session_state.save(cfg.state_path, state)
    if state is None and not orphans and not in_env:
        deps.say("No GPU session to end. Nothing costs money.")
        return 0
    if not force and await deps.song_active():
        deps.say("A song is in the studio. Ending now would make it fail.")
        deps.say(f"Wait until it is Ready, or end anyway: {CMD} session end --force")
        deps.say("(A failed song can be resumed later with Try again.)")
        return 1
    if state is not None:
        state.step = "ending"
        state.note(f"ending{': ' + reason if reason else ''}")
        session_state.save(cfg.state_path, state)
    pod_ids = list(dict.fromkeys(p for p in [keep, in_env or None, *orphans] if p))
    still: list[str] = []
    for pod_id in pod_ids:
        if not await _terminate(cfg, deps, pod_id):
            still.append(pod_id)
    if still:
        return _keep_watching(cfg, deps, state, still)
    alive = await _others(deps, pod_ids)
    _restore_env(cfg, state)
    for unit in ("worker", "api"):
        ok, msg = deps.restart(unit)
        if not ok:
            deps.say(
                f"Warning: {msg}. Restart it from PowerShell: ssh <SERVER_OPS_ALIAS> restart {unit}"
            )
    if state is not None:
        deps.say(_env_verdict(cfg, state))
        state.step = "ended"
        session_state.save(cfg.state_path, state)
        session_state.clear(cfg.state_path)
    spent, _ = await deps.spend()
    if alive:
        deps.say(f"WARNING: RunPod still lists pod {', '.join(alive)}, which this did not end.")
        deps.say("It may be costing money, and NOTHING watches it. Look in RunPod's console now.")
        deps.say(f"Spend so far: {_usd(spent)}.")
        return 1
    if alive is None:
        deps.say("Could not list RunPod's pods at the end: check its console shows none running.")
    gone = "the pod is gone" if pod_ids else "no pod was created"
    deps.say(f"Session ended: {gone} and .env is back to mock. Spend so far: {_usd(spent)}.")
    deps.say("Check RunPod's Billing page shows $0.000/hr, then record it:")
    deps.say(
        f"{CMD} reconcile --credit-start <all credit prepaid> --credit-left <balance> "
        "--as-of <UTC time>"
    )
    return 0


def _keep_watching(cfg: Config, deps: Deps, state: SessionState | None, still: list[str]) -> int:
    """A pod not confirmed gone stays guarded: the guard watches RUNPOD_POD_ID only, so that line
    must name the pod, and a pod it can't name gets told apart, not "watched" (D-117)."""
    first = still[0]
    env_file.update(
        cfg.env_path,
        {
            **_mock_lines(cfg, state),
            "RUNPOD_POD_ID": first,
            "ACE_STEP_BASE_URL": f"https://{first}-8000.proxy.runpod.net",
            "GPU_GUARD_TERMINATE": "true",
        },
    )
    if state is not None:  # the record follows what's guarded, so a later end agrees with .env
        state.pod_id = first
        session_state.save(cfg.state_path, state)
    watched = True
    for unit in ("worker", "api"):
        ok, msg = deps.restart(unit)
        if not ok:
            deps.say(
                f"Warning: {msg}. Restart it from PowerShell: ssh <SERVER_OPS_ALIAS> restart {unit}"
            )
            watched = watched and unit != "worker"
    if watched:
        deps.say(f"Pod {first} is still listed by RunPod. The guard keeps watching it.")
    else:
        deps.say(
            f"Pod {first} is still listed by RunPod, and NOTHING watches it: the worker failed."
        )
    if still[1:]:
        deps.say(f"Also still listed, and NOTHING watches it: {', '.join(still[1:])}.")
    deps.say("Terminate it in the RunPod console (Pods > the pod > Terminate),")
    deps.say(f"then run again: {CMD} session end")
    return 1


async def _terminate(cfg: Config, deps: Deps, pod_id: str) -> bool:
    """Terminate and wait until RunPod no longer has the pod. True when it's gone."""
    deps.say(f"Terminating pod {pod_id}...")
    try:
        await deps.runpod.terminate(pod_id)
    except RunPodError as exc:
        if exc.kind != "no_pod":
            deps.say(f"RunPod: {exc}")
    waited = 0.0
    while True:
        try:
            pod = await deps.runpod.pod(pod_id)
            gone = pod.status == "TERMINATED"
        except RunPodError as exc:
            gone = exc.kind == "no_pod"
        if gone:
            await deps.record_end(pod_id, deps.now())
            deps.say(f"Pod {pod_id} is gone.")
            return True
        if waited >= cfg.gone_timeout_s:
            return False
        await deps.sleep(cfg.poll_s)
        waited += cfg.poll_s


def _had(cfg: Config, state: SessionState | None, key: str) -> bool:
    """Did .env have this line before the session? Without a record, go by the file as it is."""
    if state is not None and state.env_names is not None:
        return key in state.env_names
    return env_file.has(cfg.env_path, key)


def _mock_lines(cfg: Config, state: SessionState | None) -> dict[str, str | None]:
    lines: dict[str, str | None] = {p: "mock" if _had(cfg, state, p) else None for p in PROVIDERS}
    lines["VOICE_PROVIDER"] = "off" if _had(cfg, state, "VOICE_PROVIDER") else None
    return lines


def _key_back(cfg: Config, state: SessionState) -> dict[str, str | None]:
    """Empty the GPU key's line, only while it holds the key this session wrote (D-117). Any other
    value belongs to the owner: a manual session's key is never touched."""
    current = env_file.read(cfg.env_path, GPU_KEY)
    if not state.written_sha256 or current is None:
        return {}
    if hashlib.sha256(current.encode()).hexdigest() != state.written_sha256:
        return {}
    return {GPU_KEY: "" if _had(cfg, state, GPU_KEY) else None}


def _restore_env(cfg: Config, state: SessionState | None) -> None:
    """Back to how .env is between sessions (D-117): mock providers; RUNPOD_POD_ID and
    ACE_STEP_BASE_URL empty; no terminate line and no session limit; the idle minutes as they
    were; the session's own key emptied. A line .env never had isn't left behind."""
    changes = _mock_lines(cfg, state)
    for key in ("RUNPOD_POD_ID", "ACE_STEP_BASE_URL"):
        changes[key] = "" if _had(cfg, state, key) else None
    changes["GPU_GUARD_TERMINATE"] = None
    changes["GPU_SESSION_LIMIT_USD"] = None
    if state is not None:
        changes |= _key_back(cfg, state)
        if state.env_names is not None:  # a file from older code didn't record the idle line
            changes["GPU_IDLE_STOP_MINUTES"] = state.env_idle
    env_file.update(cfg.env_path, changes)


def _env_verdict(cfg: Config, state: SessionState) -> str:
    """The before/after check of .env (D-117). Line counts and names only, never a value."""
    if state.env_sha256 is None or state.env_names is None:
        return ".env: nothing recorded before this session, so it can't be compared."
    lines, sha = env_file.fingerprint(cfg.env_path, blank=(GPU_KEY,))
    if sha == state.env_sha256:
        return (
            f".env check: {lines} lines, the same as before the session "
            "(the GPU key's line is empty; session start makes a new key)."
        )
    before, now = set(state.env_names), set(env_file.names(cfg.env_path))
    gone, added = sorted(before - now), sorted(now - before)
    detail = "; ".join(
        x
        for x in (
            f"lines lost: {', '.join(gone)}" if gone else "",
            f"lines added: {', '.join(added)}" if added else "",
        )
        if x
    )
    return (
        f"WARNING: .env is NOT the same as before the session ({state.env_lines} lines before, "
        f"{lines} now). {detail or 'The same names, but a value or the order differs.'}"
    )
