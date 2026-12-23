"""Phase 3 spend against the owner's cap, and the PC-side GPU guard (D-059).

Spend (D-065) =
- GPU sessions: closed ones at their recorded cost, an open one at elapsed time x rate;
- network volumes: GB x monthly rate, from each volume's creation until its deletion, running
  or not (`gpu_volumes`, recorded by the owner);
- stopped pods: the time a pod existed without running, at STOPPED_POD_USD_PER_HOUR. While that
  rate isn't set from RunPod's billing page, the time is reported as unknown, never as free;
- LLM calls (stage_outputs.cost_usd and llm_calls.cost_usd, priced at call time; D-083);
- spend made outside the app that the owner records in SPEND_EXTRA_USD (the LLM evaluations);
- what RunPod's own billing showed beyond OMU's estimate for the same period, from the
  latest reconciliation the owner recorded (`spend_reconciliations`). The bill wins.
It is OMU's own estimate: RunPod's and DeepSeek's dashboards are the bills.

The guard (idle stop part 2, budget stop part 3) runs in the worker every few minutes. It
stops the pod when OMU has had no GPU work for the idle time, when the session reaches its
maximum length, or when spend would pass the cap before the next check. It never starts
anything.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.config import Settings
from omu.db.models import (
    Generation,
    GpuPod,
    GpuSession,
    GpuVolume,
    LlmCall,
    SpendReconciliation,
    StageOutput,
)
from omu.db.models.enums import JobStatus
from omu.providers.runpod import PodState, RunPodClient, RunPodError

# How to settle an unknown charge before the next pod (D-115, Q3); used by start and preflight.
UNKNOWN_FIX = (
    "read RunPod's Billing page; if stopped pods cost nothing there, add "
    "STOPPED_POD_USD_PER_HOUR=0 to .env; otherwise record a reconcile read after the pod was "
    "terminated: gpu.py reconcile --credit-start <all credit you have prepaid, 15 so far> "
    "--credit-left <balance> --as-of <UTC time you read it>"
)


@dataclass(frozen=True)
class Spend:
    gpu_closed: float
    gpu_open: float
    llm: float
    volumes: float
    stopped_pods: float
    extra: float
    unexplained: float = 0.0  # RunPod's bill beyond OMU's estimate (latest reconciliation)
    unknown: tuple[str, ...] = ()  # charges OMU can't price: no sourced rate

    @property
    def runpod(self) -> float:
        return round(self.gpu_closed + self.gpu_open + self.volumes + self.stopped_pods, 4)

    @property
    def total(self) -> float:
        return round(self.runpod + self.unexplained + self.llm + self.extra, 4)


async def open_session(s: AsyncSession, pod_id: str) -> GpuSession | None:
    q = select(GpuSession).where(GpuSession.pod_id == pod_id, GpuSession.stopped_at.is_(None))
    return await s.scalar(q.order_by(GpuSession.started_at.desc()).limit(1))


def session_cost(sess: GpuSession, until: datetime) -> float:
    hours = max((until - sess.started_at).total_seconds(), 0) / 3600
    return round(hours * float(sess.hourly_rate_usd), 4)


def _hours(start: datetime, end: datetime | None, until: datetime) -> float:
    stop = min(end, until) if end is not None else until
    return max((stop - start).total_seconds(), 0) / 3600


def volume_cost(v: GpuVolume, until: datetime) -> float:
    days = _hours(v.created_on, v.deleted_on, until) / 24
    return round(float(v.size_gb) * float(v.usd_per_gb_month) * days / 30, 4)


@dataclass(frozen=True)
class RunPodEstimate:
    gpu_closed: float
    gpu_open: float
    volumes: float
    stopped_pods: float
    unknown: tuple[str, ...]

    @property
    def total(self) -> float:
        return self.gpu_closed + self.gpu_open + self.volumes + self.stopped_pods


def runpod_estimate(
    sessions: list[GpuSession],
    volumes: list[GpuVolume],
    pods: list[GpuPod],
    settings: Settings,
    until: datetime,
    covered_until: datetime | None = None,
) -> RunPodEstimate:
    """Pure: OMU's estimate of RunPod's charges up to `until`. Stopped time at an unknown rate is
    listed as unknown, never counted as free, unless a reconciliation read RunPod's bill after
    the pod was terminated (`covered_until`): the bill then includes it (D-115, Q3)."""
    closed = opened = 0.0
    for x in sessions:
        if x.started_at >= until:
            continue
        if x.stopped_at is not None and x.stopped_at <= until:
            closed += float(x.cost_usd or 0)
        else:
            opened += _hours(x.started_at, x.stopped_at, until) * float(x.hourly_rate_usd)
    stopped, unknown = 0.0, []
    for pod in pods:
        if pod.created_on >= until:
            continue
        life = _hours(pod.created_on, pod.terminated_on, until)
        running = sum(
            _hours(x.started_at, x.stopped_at, until) for x in sessions if x.pod_id == pod.pod_id
        )
        idle = max(life - running, 0)
        if idle < 1 / 60:
            continue
        covered = (
            covered_until is not None
            and pod.terminated_on is not None
            and pod.terminated_on <= covered_until
        )
        if settings.stopped_pod_usd_per_hour is None and covered:
            continue  # in the reconciled bill: the difference shows as "billed beyond estimate"
        if settings.stopped_pod_usd_per_hour is None:
            unknown.append(
                f"pod {pod.pod_id}: {idle:.1f} h stopped but not terminated, rate unknown "
                "(check RunPod's billing page; set STOPPED_POD_USD_PER_HOUR)"
            )
        else:
            stopped += idle * settings.stopped_pod_usd_per_hour
    vols = sum(volume_cost(v, until) for v in volumes if v.created_on < until)
    return RunPodEstimate(
        round(closed, 4), round(opened, 4), round(vols, 4), round(stopped, 4), tuple(unknown)
    )


async def latest_reconciliation(s: AsyncSession) -> SpendReconciliation | None:
    q = select(SpendReconciliation).where(SpendReconciliation.provider == "runpod")
    return await s.scalar(q.order_by(SpendReconciliation.as_of.desc()).limit(1))


async def spend(s: AsyncSession, settings: Settings, now: datetime | None = None) -> Spend:
    now = now or datetime.now(UTC)
    sessions = list(await s.scalars(select(GpuSession)))
    volumes = list(await s.scalars(select(GpuVolume)))
    pods = list(await s.scalars(select(GpuPod)))
    rec = await latest_reconciliation(s)
    est = runpod_estimate(
        sessions, volumes, pods, settings, now, covered_until=rec.as_of if rec else None
    )
    unexplained = 0.0
    if rec is not None:
        billed = float(rec.credit_start_usd - rec.credit_left_usd)
        then = runpod_estimate(sessions, volumes, pods, settings, rec.as_of).total
        unexplained = max(billed - then, 0.0)
    # Pipeline stages record their LLM cost on stage_outputs; the chat router and quotes on
    # llm_calls (D-083). Both count toward the cap.
    llm = float(await s.scalar(select(func.coalesce(func.sum(StageOutput.cost_usd), 0))) or 0)
    llm += float(await s.scalar(select(func.coalesce(func.sum(LlmCall.cost_usd), 0))) or 0)
    return Spend(
        est.gpu_closed,
        est.gpu_open,
        round(llm, 4),
        est.volumes,
        est.stopped_pods,
        settings.spend_extra_usd,
        round(unexplained, 4),
        est.unknown,
    )


async def record_start(
    s: AsyncSession, pod: PodState, now: datetime, notes: str | None = None
) -> GpuSession:
    sess = GpuSession(
        pod_id=pod.pod_id,
        started_at=now,
        hourly_rate_usd=Decimal(str(pod.cost_per_hr or 0)),
        notes=notes,
    )
    s.add(sess)
    await s.flush()
    return sess


def record_stop(sess: GpuSession, now: datetime, by: str) -> None:
    sess.stopped_at = now
    sess.cost_usd = Decimal(str(session_cost(sess, now)))
    sess.stopped_by = by


@dataclass
class GuardBackoff:
    """Kept in the worker's context across guard runs (D-064). A problem that won't fix itself
    (no such pod, the key refused) is logged once as a warning; after that RunPod is asked
    again only every `minutes`, not every guard interval."""

    minutes: int = 60
    problem: str | None = None
    quiet_until: datetime | None = None

    def skip(self, now: datetime) -> bool:
        return self.quiet_until is not None and now < self.quiet_until

    def failed(self, problem: str, now: datetime) -> bool:
        """Record the problem; True when it is new (log it), False when it is a repeat."""
        new = problem != self.problem
        self.problem, self.quiet_until = problem, now + timedelta(minutes=self.minutes)
        return new

    def cleared(self) -> bool:
        """RunPod answered again; True when there was a problem before (log the recovery)."""
        was = self.problem is not None
        self.problem = self.quiet_until = None
        return was


@dataclass(frozen=True)
class GuardDecision:
    stop: bool
    reason: str | None = None  # budget | session_limit | session_cap | idle_pc


@dataclass(frozen=True)
class IdleState:
    """Where the idle stop stands (D-115). `grace`: this session's first song hasn't succeeded
    yet, so the longer setup limit applies. `held`: a song is queued or running, so no idle stop.
    `stop_at`: when the idle stop comes if nothing changes (None while held)."""

    limit_minutes: int
    grace: bool
    held: bool
    stop_at: datetime | None


def idle_state(
    *,
    session_started: datetime,
    last_gpu_activity: datetime | None,
    last_success: datetime | None,
    gpu_work_active: bool,
    settings: Settings,
    pod_last_work: datetime | None = None,
) -> IdleState:
    """Pure. `last_gpu_activity`: when the newest song finished, whatever its outcome (the idle
    clock). `last_success`: when the newest SUCCEEDED song finished. The setup grace is per
    session: it ends when a song SUCCEEDS in this session (a song that failed while the models
    were still loading doesn't end it), and every new session gets it again."""
    # The pod's own report counts too (D-146): the bench, batch stems and Studio jobs aren't songs.
    idle_since = max(filter(None, [session_started, last_gpu_activity, pod_last_work]))
    grace = last_success is None or last_success <= session_started
    limit = settings.gpu_idle_stop_minutes
    if grace:
        limit = max(limit, settings.gpu_setup_idle_minutes)
    stop_at = None if gpu_work_active else idle_since + timedelta(minutes=limit)
    return IdleState(limit, grace, gpu_work_active, stop_at)


def decide(
    *,
    session_started: datetime,
    last_gpu_activity: datetime | None,
    gpu_work_active: bool,
    song_running: bool,
    last_success: datetime | None,
    spend_total: float,
    hourly_rate: float,
    now: datetime,
    settings: Settings,
    pod_last_work: datetime | None = None,
    pod_busy: bool = False,
) -> GuardDecision:
    """Pure: should the guard stop (or terminate) the running pod now? The decision table is
    docs/gpu-guard-decision-table.md (D-115). In order:
    - budget: spend plus one more interval at the pod's rate reaches the cap. Always wins, even
      mid-song (the song can be resumed with "Try again").
    - session limit (D-116): this session's cost plus one more interval reaches the owner's limit
      for the session (GPU_SESSION_LIMIT_USD). Equally strict: even mid-song.
    - session cap: the session reached its maximum. A song that is RUNNING (not just queued) may
      finish for up to gpu_session_cap_grace_minutes more; then the cap applies regardless.
    - idle: never while a song is queued or running; otherwise after the idle limit (the longer
      setup limit until this session's first song has finished)."""
    next_check = settings.gpu_guard_interval_minutes / 60
    if spend_total + hourly_rate * next_check >= settings.spend_cap_usd:
        return GuardDecision(True, "budget")
    age = now - session_started
    if (limit := settings.gpu_session_limit_usd) is not None:
        # This session's cost so far plus one more interval: the owner's own limit (D-116).
        if (max(age.total_seconds(), 0) / 3600 + next_check) * hourly_rate >= limit:
            return GuardDecision(True, "session_limit")
    cap = timedelta(minutes=settings.gpu_max_session_minutes)
    if age >= cap:
        extra = timedelta(minutes=settings.gpu_session_cap_grace_minutes)
        if not (song_running and age < cap + extra):
            return GuardDecision(True, "session_cap")
    state = idle_state(
        session_started=session_started,
        last_gpu_activity=last_gpu_activity,
        last_success=last_success,
        gpu_work_active=gpu_work_active or pod_busy,
        settings=settings,
        pod_last_work=pod_last_work,
    )
    if state.stop_at is not None and now >= state.stop_at:
        return GuardDecision(True, "idle_pc")
    return GuardDecision(False)


def pod_activity(status: dict[str, Any] | None, now: datetime) -> tuple[bool, datetime | None]:
    """(a job is queued or running on the pod, when its last real work was) from omu-gpu's
    /v1/status (D-146). An older pod, or an unreadable answer, gives (False, None): the guard then
    goes by songs alone, as before."""
    if not isinstance(status, dict):
        return False, None
    queue = status.get("queue") or {}
    busy = bool(isinstance(queue, dict) and (queue.get("queued") or queue.get("running")))
    age = status.get("last_work_age_s")
    if isinstance(age, int | float) and not isinstance(age, bool) and age >= 0:
        return busy, now - timedelta(seconds=float(age))
    return busy, None


@dataclass(frozen=True)
class GpuWork:
    active: bool  # a song is queued or running
    running: bool  # a song is running (the session-cap grace waits only for this)
    last_finished: datetime | None  # the newest song's end, any outcome (the idle clock)
    last_success: datetime | None  # the newest SUCCEEDED song's end (ends the setup grace)


async def gpu_work(s: AsyncSession) -> GpuWork:
    queued = await s.scalar(
        select(func.count())
        .select_from(Generation)
        .where(Generation.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)))
    )
    running = await s.scalar(
        select(func.count()).select_from(Generation).where(Generation.status == JobStatus.RUNNING)
    )
    last = await s.scalar(select(func.max(Generation.finished_at)))
    success = await s.scalar(
        select(func.max(Generation.finished_at)).where(Generation.status == JobStatus.SUCCEEDED)
    )
    return GpuWork(bool(queued), bool(running), last, success)


async def _mark_terminated(s: AsyncSession, pod_id: str, now: datetime, by: str) -> None:
    pod = await s.scalar(select(GpuPod).where(GpuPod.pod_id == pod_id))
    if pod is not None and pod.terminated_on is None:
        pod.terminated_on = now
        pod.notes = f"{pod.notes or ''} | terminated by the guard ({by})"


async def _halt(
    s: AsyncSession, settings: Settings, runpod: RunPodClient, pod_id: str, now: datetime, by: str
) -> str:
    """Terminate the pod (GPU_GUARD_TERMINATE, D-115) or stop it. A terminate that fails falls
    back to a stop at once, so billing for the GPU ends either way; the next check, finding the
    pod stopped, tries the terminate again."""
    if settings.gpu_guard_terminate:
        try:
            await runpod.terminate(pod_id)
        except RunPodError as exc:
            if exc.kind == "no_pod":  # already gone: nothing left to bill
                await _mark_terminated(s, pod_id, now, by)
                return "found the pod already gone"
            try:
                await runpod.stop(pod_id)
            except RunPodError as again:
                raise RunPodError(
                    f"terminate and stop both failed: {exc}; then {again}", again.kind
                ) from again
            return f"stopped the pod (terminate failed: {exc}; retried at the next check)"
        await _mark_terminated(s, pod_id, now, by)
        return "terminated the pod"
    await runpod.stop(pod_id)
    return "stopped the pod"


async def _pod_gone(s: AsyncSession, pod_id: str, now: datetime) -> None:
    """Terminated outside OMU. RunPod no longer says when, so this check's time is an upper
    bound: close the open session (so it stops accruing) and mark the pod terminated."""
    changed = False
    if (gone := await open_session(s, pod_id)) is not None:
        record_stop(gone, now, "pod_missing")
        gone.notes = (
            f"{gone.notes or ''} | RunPod had no such pod at this check; "
            "the stop time is an upper bound"
        )
        changed = True
    pod = await s.scalar(select(GpuPod).where(GpuPod.pod_id == pod_id))
    if pod is not None and pod.terminated_on is None:
        pod.terminated_on = now
        pod.notes = f"{pod.notes or ''} | terminated by this check at the latest (upper bound)"
        changed = True
    if changed:
        await s.commit()


async def guard_once(
    s: AsyncSession,
    settings: Settings,
    runpod: RunPodClient,
    now: datetime | None = None,
    gpu_status: Callable[[], Awaitable[dict[str, Any]]] | None = None,
) -> str:
    """One guard pass. Returns what it did (for the log). `gpu_status` reads omu-gpu's status:
    if the pod's own idle stop failed (its runpodctl or key couldn't stop it), the guard stops
    the pod through RunPod's API at once: the fallback for idle stop part 1 (D-062)."""
    now = now or datetime.now(UTC)
    pod_id = settings.runpod_pod_id
    try:
        pod = await runpod.pod(pod_id)
    except RunPodError as exc:
        if exc.kind == "no_pod":
            await _pod_gone(s, pod_id, now)
        raise
    if await s.scalar(select(GpuPod).where(GpuPod.pod_id == pod_id)) is None:
        # Recorded so that time stopped-but-not-terminated is counted (D-065).
        s.add(GpuPod(pod_id=pod_id, created_on=pod.created_at or now, notes="seen by the guard"))
        await s.commit()
    sess = await open_session(s, pod_id)
    if pod.status == "UNKNOWN":  # an unreadable answer is no reason to terminate a pod (D-117)
        return "RunPod's answer had no status; nothing done, checked again at the next interval"
    if not pod.running:
        done = []
        if sess is not None:  # stopped elsewhere: the pod's own watchdog, or the console
            record_stop(sess, now, "external")
            done.append("closed the open session")
        if settings.gpu_guard_terminate:  # a stopped pod keeps nothing worth keeping (D-115)
            try:
                await runpod.terminate(pod_id)
                await _mark_terminated(s, pod_id, now, "found stopped")
                done.append("terminated it")
            except RunPodError as exc:
                if exc.kind == "no_pod":  # terminated meanwhile: RunPod still listed it
                    await _mark_terminated(s, pod_id, now, "found stopped")
                    done.append("already gone")
                else:
                    done.append(f"terminate failed: {exc}; retried at the next check")
        await s.commit()
        return f"pod is {pod.status}" + (f"; {', '.join(done)}" if done else "")
    if sess is None:
        sess = await record_start(s, pod, pod.last_started_at or now, "found running by the guard")
    work = await gpu_work(s)
    total = (await spend(s, settings, now)).total
    pod_status: dict[str, Any] | None = None
    if gpu_status is not None:
        try:
            pod_status = await gpu_status()
        except Exception:  # the service may be booting or gone; the other checks still run
            pod_status = None
        failed = (pod_status or {}).get("stop_failed")
        if failed:
            did = await _halt(s, settings, runpod, pod_id, now, "pod_stop_fallback")
            record_stop(sess, now, "pod_stop_fallback")
            sess.notes = f"{sess.notes or ''} | the pod's own stop failed: {str(failed)[:300]}"
            await s.commit()
            return f"{did}: its own idle stop had failed (fallback)"
    pod_busy, pod_last = pod_activity(pod_status, now)
    decision = decide(
        session_started=sess.started_at,
        last_gpu_activity=work.last_finished,
        last_success=work.last_success,
        gpu_work_active=work.active,
        song_running=work.running,
        spend_total=total,
        hourly_rate=float(sess.hourly_rate_usd),
        now=now,
        settings=settings,
        pod_last_work=pod_last,
        pod_busy=pod_busy,
    )
    if decision.stop:
        did = await _halt(s, settings, runpod, pod_id, now, decision.reason or "guard")
        record_stop(sess, now, decision.reason or "guard")
        await s.commit()
        return f"{did}: {decision.reason}"
    await s.commit()
    return "pod running; nothing to do"
