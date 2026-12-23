"""arq worker entry point: `arq omu.worker.main.WorkerSettings`.

Runs song-generation (and, later, voice-training) jobs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings

from omu.config import Settings, get_settings
from omu.db.session import get_engine, get_sessionmaker
from omu.observability import (
    configure_logging,
    configure_sentry,
    get_logger,
    warn_if_local_auth,
)
from omu.providers.registry import build_providers
from omu.worker.audio_jobs import analyze_melody, check_voice_take, studio_job
from omu.worker.jobs import run_generation
from omu.worker.sweeper import expire_billing_grace, sweep


async def gpu_guard(ctx: dict[str, Any]) -> str:
    """The PC-side idle and budget stop for the rented pod (D-059). A pod that no longer exists
    or a refused key is reported once, then checked hourly (D-064)."""
    from omu.providers.runpod import RunPodClient, RunPodError
    from omu.services.gpu_spend import GuardBackoff, guard_once

    settings = ctx["settings"]
    if not settings.gpu_guard_enabled:  # D-067: not this machine's job
        return "disabled: GPU_GUARD_ENABLED=false"
    log = get_logger(__name__)
    backoff: GuardBackoff = ctx.setdefault("gpu_guard_backoff", GuardBackoff())
    now = datetime.now(UTC)
    if backoff.skip(now):
        return f"paused: {backoff.problem} (next check {backoff.quiet_until:%H:%M} UTC)"
    runpod = RunPodClient(settings.runpod_api_key.get_secret_value())
    gpu_status = None
    if settings.ace_step_base_url and settings.ace_step_api_key.get_secret_value():
        from omu.providers.gpu import GpuClient

        gpu = GpuClient(
            settings.ace_step_base_url,
            settings.ace_step_api_key.get_secret_value(),
            retries=0,
            spool_dir=settings.gpu_spool_dir,
        )
        gpu_status = gpu.status
    try:
        async with ctx["sessionmaker"]() as s:
            outcome = await guard_once(s, settings, runpod, gpu_status=gpu_status)
    except RunPodError as exc:
        if exc.kind == "unreachable":  # after the client's short retry: the pod is unwatched
            log.error("gpu_guard.unprotected", error=str(exc), pod_id=settings.runpod_pod_id)
            return f"UNPROTECTED: {exc}"
        if not exc.lasting:  # RunPod answered with an error: try again at the next interval
            log.warning("gpu_guard.runpod_error", error=str(exc))
            return f"error: {exc}"
        if backoff.failed(str(exc), now):
            log.warning("gpu_guard.paused", error=str(exc), next_check_minutes=backoff.minutes)
        return f"paused: {exc}"
    if backoff.cleared():
        log.info("gpu_guard.recovered")
    if outcome.startswith("RunPod's answer had no status"):
        log.warning("gpu_guard.no_status", outcome=outcome)  # every stop is on hold meanwhile
    log.info("gpu_guard", outcome=outcome)
    return outcome


_settings = get_settings()


async def ping(ctx: dict[str, Any]) -> str:
    """Trivial job used to verify the worker/queue wiring end to end."""
    return "pong"


async def startup(ctx: dict[str, Any]) -> None:
    _settings.validate_for_environment()
    configure_logging(_settings)
    configure_sentry(_settings, component="worker")
    warn_if_local_auth(_settings, component="worker")
    ctx["settings"] = _settings
    ctx["providers"] = build_providers(_settings)
    ctx["sessionmaker"] = get_sessionmaker()
    get_logger(__name__).info(
        "worker.startup",
        providers=_settings.providers,
        personal_mode=_settings.personal_mode,
        auth_mode=_settings.auth_mode,
    )


async def shutdown(ctx: dict[str, Any]) -> None:
    await get_engine().dispose()
    get_logger(__name__).info("worker.shutdown")


def cron_jobs(settings: Settings) -> list[Any]:
    jobs = [cron(sweep, minute=set(range(0, 60, 5)), unique=True)]
    # Only where GPU_GUARD_ENABLED (the server, D-067) and with a RunPod key and pod id: watch
    # the pod, stop it when idle or over budget.
    if settings.gpu_guard_scheduled:
        minutes = set(range(0, 60, settings.gpu_guard_interval_minutes))
        jobs.append(cron(gpu_guard, minute=minutes, unique=True))
    # Billing grace only matters when billing is on (not in personal mode, D-040).
    if not settings.personal_mode:
        jobs.append(cron(expire_billing_grace, minute={17}, unique=True))  # hourly
    return jobs


class WorkerSettings:
    functions: ClassVar[list[Any]] = [
        ping,
        run_generation,
        analyze_melody,
        check_voice_take,
        studio_job,
    ]
    cron_jobs: ClassVar[list[Any]] = cron_jobs(_settings)
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(_settings.redis_url)
    max_jobs = _settings.worker_max_jobs  # 1 by default (D-061)
    job_timeout = _settings.generation_job_timeout_s
    max_tries = 1  # pipeline failures refund credits; retries are an explicit user action
