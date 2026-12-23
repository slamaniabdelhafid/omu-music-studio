"""Start, stop, status and spend for the rented pod (D-059); `scripts/gpu.py` is the CLI.

Starting costs money, so it is never automatic: `start` refuses when spend has reached the
owner's stop-and-ask point ($15) or when the worst case for the session (spend so far + rate
x maximum session length) would pass the cap ($20), and otherwise asks for a typed "start".
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from omu.config import Settings
from omu.db.models import GpuPod, GpuSession, GpuVolume, SpendReconciliation
from omu.providers.gpu import REPORT, GpuClient, GpuJobFailed, GpuUnavailable
from omu.providers.runpod import PodState, RunPodClient, RunPodError
from omu.services.gpu_spend import (
    UNKNOWN_FIX,
    IdleState,
    gpu_work,
    idle_state,
    latest_reconciliation,
    open_session,
    pod_activity,
    record_start,
    record_stop,
    runpod_estimate,
    session_cost,
    spend,
    volume_cost,
)


@dataclass
class Outcome:
    code: int
    lines: list[str]


def _usd(x: float | None) -> str:
    return "?" if x is None else f"${x:.2f}"


def not_configured(settings: Settings) -> list[str]:
    missing = [
        name
        for name, ok in (
            ("RUNPOD_API_KEY", bool(settings.runpod_api_key.get_secret_value())),
            ("RUNPOD_POD_ID", bool(settings.runpod_pod_id)),
        )
        if not ok
    ]
    return [f"Not set in .env: {', '.join(missing)}."] if missing else []


def _when(x: datetime | None) -> str:
    return "now" if x is None else f"{x.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


async def spend_lines(s: AsyncSession, settings: Settings, now: datetime) -> list[str]:
    """The spend line, then one line per network volume, pod and the latest RunPod bill (D-065)."""
    sp = await spend(s, settings, now)
    beyond = f", billed beyond OMU's estimate {_usd(sp.unexplained)}" if sp.unexplained else ""
    lines = [
        f"Spend so far: {_usd(sp.total)} of {_usd(settings.spend_cap_usd)} "
        f"(RunPod: GPU {_usd(sp.gpu_closed + sp.gpu_open)}, network volumes {_usd(sp.volumes)}, "
        f"stopped pods {_usd(sp.stopped_pods)}{beyond}; LLM {_usd(sp.llm)}; "
        f"outside the app {_usd(sp.extra)}); stop and ask at {_usd(settings.spend_ask_usd)}."
    ]
    for v in await s.scalars(select(GpuVolume).order_by(GpuVolume.created_on)):
        per_day = float(v.size_gb) * float(v.usd_per_gb_month) / 30
        days = (min(v.deleted_on or now, now) - v.created_on).total_seconds() / 86400
        lines.append(
            f"Network volume {v.name} ({v.data_center or '?'}): {float(v.size_gb):g} GB at "
            f"${float(v.usd_per_gb_month):.2f}/GB-month = ${per_day:.3f}/day, "
            f"{_when(v.created_on)} to {_when(v.deleted_on)}"
            f"{' (deleted)' if v.deleted_on else ' (still billed)'}, {days:.2f} days, "
            f"{_usd(volume_cost(v, now))}"
        )
    for pod in await s.scalars(select(GpuPod).order_by(GpuPod.created_on)):
        lines.append(
            f"Pod {pod.pod_id}: created {_when(pod.created_on)}, "
            + (
                f"terminated {_when(pod.terminated_on)}"
                if pod.terminated_on
                else "not terminated (a stopped pod may still be charged for its disk)"
            )
        )
    if (rec := await latest_reconciliation(s)) is not None:
        billed = float(rec.credit_start_usd - rec.credit_left_usd)
        sessions = list(await s.scalars(select(GpuSession)))
        volumes = list(await s.scalars(select(GpuVolume)))
        pods = list(await s.scalars(select(GpuPod)))
        then = runpod_estimate(sessions, volumes, pods, settings, rec.as_of).total
        lines.append(
            f"RunPod's billing at {_when(rec.as_of)} (reported by the owner): {_usd(billed)} used "
            f"({_usd(float(rec.credit_start_usd))} -> {_usd(float(rec.credit_left_usd))} credit); "
            f"OMU's estimate for the same period {_usd(then)}, difference {_usd(billed - then)}"
        )
    lines += [f"Not counted, rate unknown: {u}" for u in sp.unknown]
    return lines


StatusFn = Callable[[], Awaitable[dict[str, Any]]]


def cuda_device(gpu_status: dict[str, Any]) -> str | None:
    """The device the GPU service's CUDA self-check ran a real matmul on, once it passed."""
    cuda = gpu_status.get("cuda_check") or {}
    device = cuda.get("device")
    return str(device) if cuda.get("ok") and device else None


async def gpu_name(
    settings: Settings, pod: PodState, gpu_status: StatusFn | None = None
) -> str | None:
    """The GPU's real name when known (D-075): RunPod's, if its reply has one (the real reply
    had none on 2026-10-20), else, while the pod runs, the device the GPU service's CUDA
    self-check passed on. None until then; never a guess from the pod's settings."""
    if pod.gpu:
        return pod.gpu
    if not pod.running or _gpu_missing(settings):
        return None
    if gpu_status is None:
        gpu_status = GpuClient(
            settings.ace_step_base_url, settings.ace_step_api_key.get_secret_value(), retries=0
        ).status
    try:
        return cuda_device(await gpu_status())
    except (GpuUnavailable, GpuJobFailed, httpx.HTTPError):
        return None  # the service isn't up yet (setup, model download)


async def status(
    s: AsyncSession,
    settings: Settings,
    runpod: RunPodClient,
    gpu_status: StatusFn | None = None,
) -> Outcome:
    now = datetime.now(UTC)
    lines = await spend_lines(s, settings, now)
    if not settings.runpod_pod_id:  # the GPU is paused, or no pod was created yet (D-064)
        return Outcome(0, ["No pod: RUNPOD_POD_ID is empty, so OMU manages no pod.", *lines])
    if problems := not_configured(settings):
        return Outcome(1, [*problems, *lines])
    try:
        pod = await runpod.pod(settings.runpod_pod_id)
    except RunPodError as exc:  # the spend comes from OMU's own records, so still show it
        if exc.kind == "unreachable":  # never "fine": nothing watches the pod (D-141)
            return Outcome(1, [f"UNPROTECTED: {exc}", *lines])
        return Outcome(1, [f"RunPod: {exc}", *lines])
    sess = await open_session(s, settings.runpod_pod_id)
    name = await gpu_name(settings, pod, gpu_status) or "GPU name shown after the CUDA check"
    head = f"Pod {pod.pod_id} ({name}): {pod.status} at {_usd(pod.cost_per_hr)}/h"
    if pod.running and sess:
        minutes = int((now - sess.started_at).total_seconds() // 60)
        head += f", running {minutes} min, this session {_usd(session_cost(sess, now))}"
    return Outcome(0, [head, *lines])


async def start(
    s: AsyncSession, settings: Settings, runpod: RunPodClient, confirm: Callable[[str], bool]
) -> Outcome:
    if problems := not_configured(settings):
        return Outcome(1, problems)
    if not settings.gpu_guard_enabled:  # D-067: no idle or budget stop here
        return Outcome(
            1,
            [
                "Not starting: GPU_GUARD_ENABLED=false, so this machine's worker doesn't stop "
                "the pod when it is idle or over budget. Start it from the server."
            ],
        )
    now = datetime.now(UTC)
    pod = await runpod.pod(settings.runpod_pod_id)
    if pod.running:
        return Outcome(0, [f"Pod {pod.pod_id} is already running."])
    if pod.cost_per_hr is None:
        return Outcome(1, ["RunPod reported no hourly rate for the pod; not starting."])
    sp = await spend(s, settings, now)
    if sp.unknown:  # D-115, Q3: an unpriced charge could hide spend past the cap
        return Outcome(
            1,
            [f"Not starting: a charge OMU can't price yet: {u}" for u in sp.unknown]
            + [f"To settle it: {UNKNOWN_FIX}."],
        )
    spent = sp.total
    if spent >= settings.spend_ask_usd:
        return Outcome(
            1,
            [
                f"Not starting: {_usd(spent)} spent has reached the stop-and-ask point "
                f"({_usd(settings.spend_ask_usd)}). Ask the owner first."
            ],
        )
    # The session cap may wait up to gpu_session_cap_grace_minutes for a running song (D-115).
    longest = settings.gpu_max_session_minutes + settings.gpu_session_cap_grace_minutes
    worst = spent + pod.cost_per_hr * longest / 60
    if worst > settings.spend_cap_usd:
        return Outcome(
            1,
            [
                f"Not starting: a full session could reach {_usd(worst)}, over the "
                f"{_usd(settings.spend_cap_usd)} cap."
            ],
        )
    question = (
        f"Start pod {pod.pod_id} ({pod.gpu or 'GPU'}) at {_usd(pod.cost_per_hr)}/h? "
        f"Spent so far {_usd(spent)} of {_usd(settings.spend_cap_usd)}; a full "
        f"{settings.gpu_max_session_minutes}-minute session, plus up to "
        f"{settings.gpu_session_cap_grace_minutes} minutes for a running song, would bring it "
        f"to {_usd(worst)}. "
        "It stops itself after "
        f"{max(settings.gpu_idle_stop_minutes, settings.gpu_setup_idle_minutes)} idle minutes "
        f"until its first song succeeds, then after {settings.gpu_idle_stop_minutes}. "
        "Type 'start' to confirm: "
    )
    if not confirm(question):
        return Outcome(1, ["Not started."])
    await runpod.start(pod.pod_id)
    await record_start(s, pod, now, "started with scripts/gpu.py")
    await s.commit()
    return Outcome(
        0,
        [
            f"Started pod {pod.pod_id}. The GPU service will be at "
            f"https://{pod.pod_id}-8000.proxy.runpod.net once it has booted.",
            f"Stop it with `python scripts/gpu.py stop`; it also stops after "
            f"{settings.gpu_idle_stop_minutes} idle minutes.",
        ],
    )


async def stop(s: AsyncSession, settings: Settings, runpod: RunPodClient) -> Outcome:
    if problems := not_configured(settings):
        return Outcome(1, problems)
    now = datetime.now(UTC)
    await runpod.stop(settings.runpod_pod_id)
    sess = await open_session(s, settings.runpod_pod_id)
    lines = [f"Asked RunPod to stop pod {settings.runpod_pod_id}."]
    if sess is not None:
        record_stop(sess, now, "owner")
        lines.append(f"This session cost {_usd(float(sess.cost_usd or 0))}.")
    await s.commit()
    total = (await spend(s, settings, now)).total
    lines.append(f"Spend so far: {_usd(total)} of {_usd(settings.spend_cap_usd)}.")
    return Outcome(0, lines)


async def _saved_then_spend(
    s: AsyncSession, settings: Settings, skip_first: bool = False
) -> Outcome:
    """After a record is committed, show spend. If the database is older than the code (a table
    the spend sum reads is missing), the record is already saved: say so instead of crashing
    (seen 2026-10-21 on a dev database two migrations behind; D-096)."""
    try:
        lines = await spend_lines(s, settings, datetime.now(UTC))
    except DBAPIError:
        await s.rollback()
        return Outcome(
            0,
            [
                "Saved. Spend not shown: the database schema is older than this code;"
                " run `alembic upgrade head` in apps/api (back up first)."
            ],
        )
    return Outcome(0, lines[1:] if skip_first else lines)


async def record_volume(
    s: AsyncSession,
    settings: Settings,
    name: str,
    *,
    size_gb: float | None = None,
    data_center: str | None = None,
    created: datetime | None = None,
    deleted: datetime | None = None,
    rate: float | None = None,
    note: str | None = None,
) -> Outcome:
    """Add a network volume (size and creation time), or record its deletion (D-065)."""
    v = await s.scalar(select(GpuVolume).where(GpuVolume.name == name))
    if v is None:
        if size_gb is None or created is None:
            return Outcome(1, [f"No volume {name!r} yet: give --gb and --created to add it."])
        v = GpuVolume(
            name=name,
            size_gb=Decimal(str(size_gb)),
            data_center=data_center,
            created_on=created,
            usd_per_gb_month=Decimal(str(rate or settings.network_volume_usd_per_gb_month)),
        )
        s.add(v)
    if deleted is not None:
        if deleted < v.created_on:
            return Outcome(1, ["The deletion time is before the volume's creation."])
        v.deleted_on = deleted
    if note:
        v.notes = f"{v.notes} | {note}" if v.notes else note
    await s.commit()
    return await _saved_then_spend(s, settings, skip_first=True)


async def record_created(s: AsyncSession, pod_id: str, created: datetime, rate: float) -> None:
    """`session start` just created the pod: record it and open its session at RunPod's creation
    time. Before this, a pod that failed before the guard's first check was recorded only by
    `session end`, created and terminated at the same minute, so its time was never counted
    (S1 2026-12-12, D-168). Safe to repeat: a resumed session finds both rows and adds nothing."""
    if await s.scalar(select(GpuPod).where(GpuPod.pod_id == pod_id)) is None:
        s.add(GpuPod(pod_id=pod_id, created_on=created, notes="recorded by session start"))
    if await open_session(s, pod_id) is None:
        s.add(
            GpuSession(
                pod_id=pod_id,
                started_at=created,
                hourly_rate_usd=Decimal(str(round(rate, 4))),
                notes="started by session start",
            )
        )
    await s.commit()


async def record_pod(
    s: AsyncSession,
    settings: Settings,
    pod_id: str,
    *,
    created: datetime | None = None,
    terminated: datetime | None = None,
    note: str | None = None,
) -> Outcome:
    """Add a pod (creation time) or record its termination, so stopped time is counted (D-065).
    A termination also closes the pod's open session at that time: a pod terminated by hand
    while the guard couldn't see it (2026-11-19) otherwise kept its session open, and the
    estimate kept growing (D-164)."""
    pod = await s.scalar(select(GpuPod).where(GpuPod.pod_id == pod_id))
    if pod is None:
        if created is None:
            return Outcome(1, [f"No pod {pod_id!r} recorded yet: give --created to add it."])
        pod = GpuPod(pod_id=pod_id, created_on=created)
        s.add(pod)
    closed = []
    if terminated is not None:
        pod.terminated_on = terminated
        when = f"{terminated:%Y-%m-%d %H:%M} UTC"
        while (sess := await open_session(s, pod_id)) is not None:
            if sess.started_at > terminated:
                await s.rollback()
                return Outcome(1, [f"Pod {pod_id}: a session started after {when}; check it."])
            record_stop(sess, terminated, "owner_console")
            await s.flush()
            cost, rate = float(sess.cost_usd or 0), float(sess.hourly_rate_usd)
            closed.append(
                f"Pod {pod_id}: closed its open session at {when} (${cost:.2f} at ${rate:.2f}/h)."
            )
    if note:
        pod.notes = f"{pod.notes} | {note}" if pod.notes else note
    await s.commit()
    out = await _saved_then_spend(s, settings)
    return Outcome(out.code, [*closed, *out.lines])


async def reconcile(
    s: AsyncSession,
    settings: Settings,
    *,
    credit_start: float,
    credit_left: float,
    as_of: datetime,
    note: str | None = None,
) -> Outcome:
    """Record what RunPod's billing page says was used (D-065). Beyond OMU's estimate for the
    same period, the difference is added to spend."""
    if credit_left > credit_start:
        return Outcome(1, ["Credit left is more than the starting credit."])
    s.add(
        SpendReconciliation(
            provider="runpod",
            as_of=as_of,
            credit_start_usd=Decimal(str(credit_start)),
            credit_left_usd=Decimal(str(credit_left)),
            notes=note,
        )
    )
    await s.commit()
    return await _saved_then_spend(s, settings)


def _gpu_client(settings: Settings) -> GpuClient:
    return GpuClient(
        settings.ace_step_base_url,
        settings.ace_step_api_key.get_secret_value(),
        spool_dir=settings.gpu_spool_dir,
        job_timeout_s=settings.gpu_job_timeout_s,
    )


def _model_check(st: dict[str, Any]) -> list[str]:
    """D-146: the model ACE-Step really loaded, next to the one OMU asks for (D-144)."""
    asked = (st.get("models") or {}).get("dit")
    loaded = st.get("acestep")
    if not isinstance(loaded, dict):
        return ["ACE-Step's loaded model: not reported (an older pod). Use the pod terminal check."]
    if not loaded.get("loaded_model"):
        return [f"ACE-Step's loaded model: unknown ({loaded.get('error') or 'no answer'})."]
    line = (
        f"ACE-Step has loaded: {loaded['loaded_model']} (LM {loaded.get('loaded_lm_model')}); "
        f"asked for {asked}."
    )
    if asked and loaded["loaded_model"] != asked:
        line += " That is NOT the model asked for: ACE-Step falls back to its loaded model."
    return [line]


def gpu_client(settings: Settings) -> GpuClient:
    return _gpu_client(settings)


def not_ready_for_gpu(settings: Settings) -> list[str]:
    return _gpu_missing(settings)


def _gpu_missing(settings: Settings) -> list[str]:
    missing = [
        name
        for name, ok in (
            ("ACE_STEP_BASE_URL", bool(settings.ace_step_base_url)),
            ("ACE_STEP_API_KEY", len(settings.ace_step_api_key.get_secret_value()) >= 32),
        )
        if not ok
    ]
    return [f"Not set (or too short) in .env: {', '.join(missing)}."] if missing else []


def _mins(seconds: float) -> str:
    seconds = max(int(seconds), 0)
    return f"{seconds // 60} min {seconds % 60} s"


def pod_idle_line(status: dict[str, Any]) -> str:
    """The pod's own watchdog (D-062): the backstop if the server can't act."""
    left = status.get("idle_stop_in_s")
    if not isinstance(left, int | float) or isinstance(left, bool):
        return "Pod's own idle stop (backstop, on the pod): not reported"
    return f"Pod's own idle stop (backstop, on the pod): in {_mins(left)}"


def guard_idle_line(idle: IdleState | None, now: datetime, *, interval_minutes: int) -> str:
    """The server's guard (the session's --idle, D-115): it acts first. S2 (2026-12-17, D-170):
    `health` printed only the pod's clock, which read as the guard's."""
    head = "Guard idle stop (server): "
    if idle is None:
        return head + "no open session record, so the guard isn't counting idle time."
    if idle.held or idle.stop_at is None:
        return head + "on hold, GPU work is queued or running."
    why = (
        f"setup grace: {idle.limit_minutes} min until this session's first song finishes"
        if idle.grace
        else f"{idle.limit_minutes} min after the last GPU work"
    )
    late = f"the guard checks every {interval_minutes} min, so up to {interval_minutes} min later"
    left = (idle.stop_at - now).total_seconds()
    if left <= 0:
        return head + f"due now; it acts at its next check ({why}; {late})."
    return (
        head
        + f"in {int(left // 60)} min, at {idle.stop_at:%H:%M} UTC ({why}; {late}). It acts first."
    )


async def guard_idle(
    s: AsyncSession, settings: Settings, status: dict[str, Any], now: datetime
) -> IdleState | None:
    """Where the guard's idle stop stands, as the guard itself computes it (songs, and the pod's
    own report of its last work, which counts the bench)."""
    sess = await open_session(s, settings.runpod_pod_id)
    if sess is None:
        return None
    work = await gpu_work(s)
    pod_busy, pod_last = pod_activity(status, now)
    return idle_state(
        session_started=sess.started_at,
        last_gpu_activity=work.last_finished,
        last_success=work.last_success,
        gpu_work_active=work.active or pod_busy,
        settings=settings,
        pod_last_work=pod_last,
    )


async def health(
    settings: Settings,
    gpu: GpuClient | None = None,
    guard: Callable[[dict[str, Any]], Awaitable[IdleState | None]] | None = None,
    now: datetime | None = None,
) -> Outcome:
    """The GPU service's own report: CUDA self-check, models, queue, temp files, and both idle
    clocks. Talks to omu-gpu (and, with `guard`, the database), never to RunPod."""
    if problems := _gpu_missing(settings):
        return Outcome(1, problems)
    st = await (gpu or _gpu_client(settings)).status()
    cuda = st.get("cuda_check") or {}
    healthy = "healthy" if st.get("healthy") else "NOT healthy"
    detail = (
        f" on {cuda.get('device')} ({cuda.get('vram_gb')} GB, compute "
        f"{cuda.get('capability')}), 4096x4096 matmul {cuda.get('matmul_ms')} ms, "
        f"max error {cuda.get('max_abs_error')}"
        if cuda.get("ok")
        else f": {cuda.get('error')}"
    )
    lines = [
        f"GPU service: {healthy} (backend {st.get('backend')})",
        f"CUDA self-check: {'passed' if cuda.get('ok') else 'FAILED'}{detail}",
        f"Models: {st.get('models')}",
        *_model_check(st),
        f"Queue: {st.get('queue')}; temp files on the host: {st.get('temp_bytes')} bytes",
    ]
    if guard is None:
        lines.append("Guard idle stop (server): not known here (run gpu.py health on the server)")
    else:
        try:
            idle = await guard(st)
            lines.append(
                guard_idle_line(
                    idle,
                    now or datetime.now(UTC),
                    interval_minutes=settings.gpu_guard_interval_minutes,
                )
            )
        except DBAPIError as exc:
            lines.append(
                f"Guard idle stop (server): the database can't be read ({type(exc).__name__})"
            )
    lines.append(pod_idle_line(st))
    if st.get("stop_requested"):
        lines.append(f"The pod's own idle stop was requested: {st['stop_requested']}")
    return Outcome(0 if st.get("healthy") else 1, lines)


async def smoke(settings: Settings, gpu: GpuClient | None = None, seconds: int = 10) -> Outcome:
    """One short instrumental take straight through the GPU service (no song, no LLM), landed
    in the spool folder like any take. For the first session's test generation."""
    if problems := _gpu_missing(settings):
        return Outcome(1, problems)
    params = {
        "caption": "test, warm piano, soft drums",
        "lyrics": "[Instrumental]",
        "duration_s": seconds,
        "seed": 1,
        "use_lm": False,
    }
    key = f"smoke-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    result = await (gpu or _gpu_client(settings)).run("generate", params, {}, key)
    name = next(n for n in result.files if n != REPORT)  # a newer pod adds acestep.json (D-145)
    path = result.files[name]
    out = next(o for o in result.manifest if o["name"] == name)
    lines = [
        f"Test take ready: {path} ({out.get('duration_s')} s, {len(result.outputs[name])} bytes)",
        f"GPU seconds: {result.gpu_seconds:.1f}. The host's copy was deleted after this PC "
        "verified the file from disk.",
    ]
    if REPORT in result.outputs:
        report = json.loads(result.outputs[REPORT])
        lines.append(
            f"ACE-Step used: {report.get('dit_model')} (LM {report.get('lm_model')}) for this take."
        )
    else:
        lines.append("ACE-Step's report of the model it used: not available (an older pod).")
    return Outcome(0, lines)


async def transcribe_check(settings: Settings, gpu: GpuClient | None = None) -> Outcome:
    """The critic's path (D-112): transcribe a generated 3-second tone on the GPU. The text may
    be empty; what matters is that Whisper ran (av 19 broke exactly this on 2026-10-31)."""
    if problems := _gpu_missing(settings):
        return Outcome(1, problems)
    import io

    import numpy as np
    import soundfile as sf

    tone = (0.1 * np.sin(2 * np.pi * 440 * np.arange(48_000) / 16_000)).astype("float32")
    buf = io.BytesIO()
    sf.write(buf, tone, 16_000, format="WAV")
    key = f"transcribe-check-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    result = await (gpu or _gpu_client(settings)).run(
        "transcribe", {}, {"audio": buf.getvalue()}, key
    )
    return Outcome(0, [f"Transcription check passed ({result.gpu_seconds:.1f} GPU seconds)."])
