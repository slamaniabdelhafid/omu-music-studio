"""GPU status for the sidebar pill and `scripts/gpu.py status` (D-059). Read-only: this route
never starts or stops anything."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request

from omu.api.deps import PrincipalDep, SessionDep, SettingsDep
from omu.api.schemas import GpuStatusOut
from omu.providers.runpod import RunPodClient, RunPodError
from omu.services.gpu_control import gpu_name
from omu.services.gpu_spend import gpu_work, idle_state, open_session, session_cost, spend

router = APIRouter(prefix="/v1", tags=["gpu"])
CACHE_S = 30.0
LASTING_S = 3600.0


@router.get("/gpu")
async def gpu_status(
    request: Request, s: SessionDep, _p: PrincipalDep, settings: SettingsDep
) -> GpuStatusOut:
    now = datetime.now(UTC)
    sp = await spend(s, settings, now)
    base: dict[str, Any] = {
        "spend_usd": sp.total,
        "unpriced_pods": len(sp.unknown),
        "cap_usd": settings.spend_cap_usd,
        "ask_at_usd": settings.spend_ask_usd,
        "idle_stop_minutes": settings.gpu_idle_stop_minutes,
        "terminates": settings.gpu_guard_terminate,
    }
    if not settings.runpod_configured:
        return GpuStatusOut(status="not_configured", **base)
    cache: dict[str, Any] = request.app.state.__dict__.setdefault("gpu_cache", {})
    if cache.get("at", 0) + CACHE_S < time.monotonic():
        try:
            fresh = await RunPodClient(settings.runpod_api_key.get_secret_value()).pod(
                settings.runpod_pod_id
            )
            name = await gpu_name(settings, fresh)  # the CUDA check's device (D-075)
            cache.update(at=time.monotonic(), pod=fresh, name=name, error=None)
        except RunPodError as exc:
            # A terminated pod or a refused key won't fix itself: ask again hourly (D-064).
            later = LASTING_S - CACHE_S if exc.lasting else 0.0
            cache.update(at=time.monotonic() + later, pod=None, error=str(exc))
    pod = cache.get("pod")
    if pod is None:
        return GpuStatusOut(status="unknown", detail=cache.get("error"), **base)
    sess = await open_session(s, settings.runpod_pod_id) if pod.running else None
    if sess is not None:  # where the guard's idle stop stands (D-115, 5d)
        work = await gpu_work(s)
        idle = idle_state(
            session_started=sess.started_at,
            last_gpu_activity=work.last_finished,
            last_success=work.last_success,
            gpu_work_active=work.active,
            settings=settings,
        )
        cap_at = sess.started_at + timedelta(minutes=settings.gpu_max_session_minutes)
        base |= {
            "idle_stop_minutes": idle.limit_minutes,
            "idle_stop_in_s": (
                max(int((idle.stop_at - now).total_seconds()), 0) if idle.stop_at else None
            ),
            "setup_grace": idle.grace,
            "song_holds": idle.held,
            "song_running": work.running,
            "session_cap_in_s": max(int((cap_at - now).total_seconds()), 0),
        }
    return GpuStatusOut(
        status="running" if pod.running else "stopped",
        gpu=cache.get("name"),
        hourly_rate_usd=pod.cost_per_hr,
        running_for_s=int((now - sess.started_at).total_seconds()) if sess else None,
        session_cost_usd=session_cost(sess, now) if sess else None,
        **base,
    )
