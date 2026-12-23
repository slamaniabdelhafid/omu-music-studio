"""Spend tracking, the PC-side idle/budget/session stops, and `start`'s refusals (D-059),
against a fake RunPod API and omu_test. Nothing here calls RunPod."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from omu.config import Settings
from omu.db.models import GpuPod, GpuSession, GpuVolume, SpendReconciliation
from omu.db.session import get_sessionmaker
from omu.providers.runpod import RunPodClient, RunPodError
from omu.services import gpu_control
from omu.services.gpu_spend import guard_once, spend
from tests.integration.conftest import isolated_settings

pytestmark = pytest.mark.integration
NOW = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


class FakeRunPod:
    def __init__(
        self, status: str = "EXITED", rate: float = 0.89, name: str | None = "RTX 4090"
    ) -> None:
        self.status, self.rate, self.name = status, rate, name  # name None: as the real API
        self.calls: list[str] = []
        self.fail_terminate = False
        self.terminate_says_gone = False
        self.fail_stop = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        """RunPod's REST API v2 (D-147): GET /v2/pods/{id}, POST /v2/pods/{id}/action with
        {"action": "start" | "stop"}, DELETE /v2/pods/{id} (204), RFC 9457 errors. An action is
        recorded as "POST <path>:<action>"."""
        call = f"{request.method} {request.url.path}"
        if request.url.path.endswith("/action"):
            call += ":" + json.loads(request.content)["action"]
        self.calls.append(call)
        if request.headers.get("authorization") != "Bearer rp-test-key":
            return httpx.Response(401, json={"title": "Unauthorized", "status": 401, "detail": "x"})
        gone = {"title": "Not Found", "status": 404, "detail": "The requested Pod does not exist."}
        if self.status == "TERMINATED_AND_GONE":  # what RunPod answers once a pod is terminated
            return httpx.Response(404, json=gone)
        if request.method == "DELETE":  # terminate: 204 (D-115, v2)
            if self.terminate_says_gone:
                return httpx.Response(404, json=gone)
            if self.fail_terminate:
                return httpx.Response(
                    500, json={"title": "Error", "status": 500, "detail": "later"}
                )
            self.status = "TERMINATED_AND_GONE"
            return httpx.Response(204)
        if call.endswith(":start"):
            self.status = "RUNNING"
            return httpx.Response(200, json=self.pod())
        if call.endswith(":stop"):
            if self.fail_stop:
                return httpx.Response(
                    500, json={"title": "Error", "status": 500, "detail": "later"}
                )
            self.status = "EXITED"
            return httpx.Response(200, json=self.pod())
        return httpx.Response(200, content=json.dumps(self.pod()).encode())

    def pod(self) -> dict[str, Any]:
        return {
            "id": "pod123",
            "name": "omu-pod",
            "status": self.status,
            "cost": self.rate,
            "startedAt": "2026-10-20T11:00:00Z",
            **({"gpu": {"id": "NVIDIA GeForce RTX 4090", "count": 1}} if self.name else {}),
        }

    def client(self) -> RunPodClient:
        http = httpx.AsyncClient(
            base_url=RunPodClient.BASE, transport=httpx.MockTransport(self.handler)
        )
        return RunPodClient("rp-test-key", http=http)


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "runpod_api_key": SecretStr("rp-test-key"),
        "runpod_pod_id": "pod123",
    }
    return isolated_settings(**(base | kw))


async def add_session(started: datetime, stopped: datetime | None, rate: str = "0.89") -> None:
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            GpuSession(
                pod_id="pod123",
                started_at=started,
                stopped_at=stopped,
                hourly_rate_usd=Decimal(rate),
                cost_usd=Decimal(
                    str(round((stopped - started).total_seconds() / 3600 * float(rate), 4))
                )
                if stopped
                else None,
            )
        )


async def test_spend_adds_sessions_llm_volume_and_outside_spend() -> None:
    await add_session(NOW - timedelta(hours=3), NOW - timedelta(hours=1))  # 2 h at 0.89
    await add_session(NOW - timedelta(minutes=30), None)  # open, 0.5 h so far
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            GpuVolume(
                name="vol",
                size_gb=Decimal(50),
                usd_per_gb_month=Decimal("0.07"),
                created_on=NOW - timedelta(days=2),  # before the first session (D-065)
            )
        )
    st = settings(spend_extra_usd=0.11)
    async with get_sessionmaker()() as s:
        sp = await spend(s, st, NOW)
    assert sp.gpu_closed == pytest.approx(1.78)
    assert sp.gpu_open == pytest.approx(0.445)
    # 50 GB x $0.07/month for 2 days of a 30-day month, from the volume's creation
    assert sp.volumes == pytest.approx(50 * 0.07 * 2 / 30, abs=1e-4)
    assert sp.total == pytest.approx(1.78 + 0.445 + sp.volumes + 0.11, abs=1e-3)


async def test_guard_records_runpods_start_time() -> None:
    """v2 (D-147) gives startedAt in ISO 8601 with milliseconds. (v1's odd form,
    `2026-10-20 17:09:03.447 +0000 UTC`, is still parsed: `_when`.)"""
    rp = FakeRunPod(status="RUNNING")
    real = rp.handler

    def handler(request: httpx.Request) -> httpx.Response:
        r = real(request)
        if request.method == "GET":
            body = json.loads(r.content) | {"startedAt": "2026-10-20T11:00:00.447Z"}
            body.pop("gpu")  # a reply without the gpu field still records the session
            return httpx.Response(200, json=body)
        return r

    rp.handler = handler  # type: ignore[method-assign]
    async with get_sessionmaker()() as s:
        await guard_once(s, settings(), rp.client(), now=datetime(2026, 10, 20, 11, 4, tzinfo=UTC))
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.started_at == datetime(2026, 10, 20, 11, 0, 0, 447000, tzinfo=UTC)


async def test_guard_stops_an_idle_pod_and_records_the_session() -> None:
    rp = FakeRunPod(status="RUNNING")
    st = settings(gpu_idle_stop_minutes=3, gpu_setup_idle_minutes=1)
    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s, st, rp.client(), now=datetime(2026, 10, 20, 11, 4, tzinfo=UTC)
        )
    assert outcome == "stopped the pod: idle_pc"
    assert rp.calls[-1] == "POST /v2/pods/pod123/action:stop"
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.notes == "found running by the guard" and sess.stopped_by == "idle_pc"
    assert float(sess.cost_usd or 0) == pytest.approx(0.89 * 4 / 60, abs=1e-3)


async def test_guard_budget_stop() -> None:
    rp = FakeRunPod(status="RUNNING")
    st = settings(spend_extra_usd=19.99, gpu_idle_stop_minutes=60)
    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s, st, rp.client(), now=datetime(2026, 10, 20, 11, 1, tzinfo=UTC)
        )
    assert outcome == "stopped the pod: budget" and rp.status == "EXITED"


async def test_guard_closes_a_session_stopped_elsewhere() -> None:
    await add_session(NOW - timedelta(minutes=20), None)
    rp = FakeRunPod(status="EXITED")
    async with get_sessionmaker()() as s:
        outcome = await guard_once(s, settings(), rp.client(), now=NOW)
    assert "closed the open session" in outcome
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.stopped_by == "external" and sess.cost_usd is not None


async def test_start_asks_first_and_records_the_session() -> None:
    rp = FakeRunPod()
    questions: list[str] = []
    async with get_sessionmaker()() as s:
        refused = await gpu_control.start(
            s, settings(), rp.client(), lambda q: questions.append(q) or False
        )
        assert refused.lines == ["Not started."] and rp.status == "EXITED"
        ok = await gpu_control.start(s, settings(), rp.client(), lambda q: True)
    assert ok.code == 0 and rp.status == "RUNNING"
    # 0.89/h x (180 + 15 minutes for a running song) = $2.89
    assert (
        "a full 180-minute session, plus up to 15 minutes for a running song, would bring it "
        "to $2.89" in questions[0]
    )
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.stopped_at is None and float(sess.hourly_rate_usd) == pytest.approx(0.89)


async def test_start_refuses_at_the_ask_point_and_over_the_cap() -> None:
    rp = FakeRunPod()
    async with get_sessionmaker()() as s:
        at_ask = await gpu_control.start(
            s, settings(spend_extra_usd=15.0), rp.client(), lambda q: True
        )
        over = await gpu_control.start(
            s,
            settings(spend_extra_usd=14.0, gpu_max_session_minutes=480),
            rp.client(),
            lambda q: True,
        )
    assert "stop-and-ask point" in at_ask.lines[0]
    assert "over the $20.00 cap" in over.lines[0]  # 14 + 8 h x 0.89 = 21.12
    assert rp.status == "EXITED" and not any(c.endswith(":start") for c in rp.calls)


async def test_stop_closes_the_session() -> None:
    rp = FakeRunPod(status="RUNNING")
    await add_session(datetime.now(UTC) - timedelta(minutes=10), None)
    async with get_sessionmaker()() as s:
        out = await gpu_control.stop(s, settings(), rp.client())
    assert out.code == 0 and rp.status == "EXITED"
    assert out.lines[1].startswith("This session cost $0.1")


async def test_missing_settings_and_a_bad_key_are_explained() -> None:
    rp = FakeRunPod()
    async with get_sessionmaker()() as s:
        out = await gpu_control.status(s, settings(runpod_pod_id=""), rp.client())
        assert out.code == 0 and out.lines[0].startswith("No pod: RUNPOD_POD_ID is empty")
        assert out.lines[1].startswith("Spend so far:") and rp.calls == []
        out = await gpu_control.status(s, settings(runpod_api_key=SecretStr("")), rp.client())
        assert out.code == 1 and out.lines[0] == "Not set in .env: RUNPOD_API_KEY."
    bad = RunPodClient(
        "wrong",
        http=httpx.AsyncClient(
            base_url=RunPodClient.BASE, transport=httpx.MockTransport(FakeRunPod().handler)
        ),
    )
    with pytest.raises(RunPodError, match="refused the key"):
        await bad.pod("pod123")


async def test_status_explains_a_terminated_pod_and_a_disabled_key() -> None:
    """The pause on 2026-10-20: the pod terminated, the key disabled. Status still shows spend."""
    gone = FakeRunPod(status="TERMINATED_AND_GONE")
    disabled = RunPodClient(
        "disabled",
        http=httpx.AsyncClient(
            base_url=RunPodClient.BASE, transport=httpx.MockTransport(FakeRunPod().handler)
        ),
    )
    async with get_sessionmaker()() as s:
        out = await gpu_control.status(s, settings(), gone.client())
        assert (
            out.code == 1
            and "no such pod" in out.lines[0]
            and "blank RUNPOD_POD_ID" in out.lines[0]
        )
        assert out.lines[1].startswith("Spend so far:")
        out = await gpu_control.status(s, settings(), disabled)
        assert (
            out.code == 1 and "refused the key (401)" in out.lines[0] and "disabled" in out.lines[0]
        )
        assert out.lines[1].startswith("Spend so far:")


class Log:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.infos: list[str] = []

    def warning(self, event: str, **kw: Any) -> None:
        self.warnings.append(event)

    def info(self, event: str, **kw: Any) -> None:
        self.infos.append(event)


@pytest.mark.parametrize("problem", ["pod terminated", "key disabled"])
async def test_worker_guard_reports_a_lasting_problem_once_then_backs_off(
    monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    import omu.providers.runpod as runpod_module
    import omu.worker.main as worker_main
    from omu.services.gpu_spend import GuardBackoff

    rp = FakeRunPod(status="TERMINATED_AND_GONE" if problem == "pod terminated" else "RUNNING")
    key = "rp-test-key" if problem == "pod terminated" else "disabled"
    monkeypatch.setattr(
        runpod_module,
        "RunPodClient",
        lambda _key: RunPodClient(
            key,
            http=httpx.AsyncClient(
                base_url=RunPodClient.BASE, transport=httpx.MockTransport(rp.handler)
            ),
        ),
    )
    log = Log()
    monkeypatch.setattr(worker_main, "get_logger", lambda name: log)
    await add_session(datetime.now(UTC) - timedelta(minutes=20), None)  # left open
    ctx: dict[str, Any] = {
        "settings": settings(ace_step_base_url=""),
        "sessionmaker": get_sessionmaker(),
    }
    first = await worker_main.gpu_guard(ctx)
    assert first.startswith("paused: ") and log.warnings == ["gpu_guard.paused"]
    calls = len(rp.calls)
    for _ in range(3):  # the next guard intervals: no RunPod call, no new warning
        assert (await worker_main.gpu_guard(ctx)).startswith("paused: ")
    assert len(rp.calls) == calls and log.warnings == ["gpu_guard.paused"]
    backoff: GuardBackoff = ctx["gpu_guard_backoff"]
    assert backoff.quiet_until is not None
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    if problem == "pod terminated":  # closed so it stops accruing; the time is an upper bound
        assert sess.stopped_by == "pod_missing" and "upper bound" in (sess.notes or "")
    else:  # the key can't see the pod, so the session is left for the owner to check
        assert sess.stopped_at is None
    # An hour later RunPod answers again (the key replaced, or a pod with this id exists).
    backoff.quiet_until = datetime.now(UTC) - timedelta(seconds=1)
    rp.status, key = "EXITED", "rp-test-key"
    assert not (await worker_main.gpu_guard(ctx)).startswith("paused")
    assert log.infos[0] == "gpu_guard.recovered" and backoff.problem is None


async def test_guard_falls_back_when_the_pods_own_stop_failed() -> None:
    """Idle stop part 1 failed on the pod (its runpodctl or key couldn't stop it): the PC stops
    the pod through RunPod's API at once, without waiting for its own idle time."""
    rp = FakeRunPod(status="RUNNING")

    async def status_with_failure() -> dict[str, Any]:
        return {"stop_failed": "`runpodctl pod stop $RUNPOD_POD_ID` exited with 1: forbidden"}

    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s,
            settings(gpu_idle_stop_minutes=60),
            rp.client(),
            now=datetime(2026, 10, 20, 11, 2, tzinfo=UTC),
            gpu_status=status_with_failure,
        )
    assert outcome == "stopped the pod: its own idle stop had failed (fallback)"
    assert rp.status == "EXITED"
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.stopped_by == "pod_stop_fallback" and "exited with 1" in (sess.notes or "")


async def test_guard_ignores_an_unreachable_gpu_service() -> None:
    rp = FakeRunPod(status="RUNNING")

    async def down() -> dict[str, Any]:
        raise ConnectionError("booting")

    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s,
            settings(gpu_idle_stop_minutes=60),
            rp.client(),
            now=datetime(2026, 10, 20, 11, 2, tzinfo=UTC),
            gpu_status=down,
        )
    assert outcome == "pod running; nothing to do" and rp.status == "RUNNING"


async def test_budget_stop_end_to_end_through_the_worker_cron(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker's real `gpu_guard` job, as the cron runs it, against a fake RunPod API: a
    running pod with spend at the cap is stopped for the budget. No pod, no RunPod call."""
    import omu.providers.runpod as runpod_module
    from omu.worker.main import gpu_guard

    rp = FakeRunPod(status="RUNNING")
    monkeypatch.setattr(runpod_module, "RunPodClient", lambda key: rp.client())
    st = settings(spend_extra_usd=19.99, ace_step_base_url="")
    outcome = await gpu_guard({"settings": st, "sessionmaker": get_sessionmaker()})
    assert outcome == "stopped the pod: budget"
    assert rp.calls[-1] == "POST /v2/pods/pod123/action:stop" and rp.status == "EXITED"
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.stopped_by == "budget"


async def test_status_names_the_gpu_from_the_cuda_check_when_runpod_doesnt() -> None:
    """D-075: the real reply has no GPU name; the CUDA self-check's device is shown once it
    passed, and a plain note until then."""
    rp = FakeRunPod(status="RUNNING", name=None)
    st = settings(
        ace_step_base_url="https://pod123-8000.proxy.runpod.net",
        ace_step_api_key=SecretStr("k" * 40),
    )

    async def passed() -> dict[str, Any]:
        return {"cuda_check": {"ok": True, "device": "NVIDIA GeForce RTX 4090"}}

    async def not_up() -> dict[str, Any]:
        raise httpx.ConnectError("refused")

    async with get_sessionmaker()() as s:
        out = await gpu_control.status(s, st, rp.client(), gpu_status=passed)
        assert out.lines[0].startswith("Pod pod123 (NVIDIA GeForce RTX 4090): RUNNING at $0.89/h")
        out = await gpu_control.status(s, st, rp.client(), gpu_status=not_up)
        assert out.lines[0].startswith("Pod pod123 (GPU name shown after the CUDA check): RUNNING")


async def add_generation(status: str, finished: datetime | None) -> None:
    from omu.db.models import Generation, Song, Workspace
    from omu.db.models.enums import GenerationKind, JobStatus

    async with get_sessionmaker()() as s, s.begin():
        ws = Workspace(name="setup test")
        s.add(ws)
        await s.flush()
        song = Song(workspace_id=ws.id, title="first GPU song")
        s.add(song)
        await s.flush()
        s.add(
            Generation(
                workspace_id=ws.id,
                song_id=song.id,
                kind=GenerationKind.CREATE,
                input={},
                status=JobStatus(status),
                finished_at=finished,
            )
        )


# --- D-115: the decision table through guard_once (docs/gpu-guard-decision-table.md) --------

IDLE = {"gpu_idle_stop_minutes": 3, "gpu_setup_idle_minutes": 1}
STARTED = datetime(2026, 10, 20, 11, 0, tzinfo=UTC)  # FakeRunPod's startedAt (v2)


async def pod_row() -> GpuPod:
    async with get_sessionmaker()() as s:
        pod = await s.scalar(select(GpuPod).where(GpuPod.pod_id == "pod123"))
    assert pod is not None
    return pod


async def test_an_answer_without_a_status_never_terminates_a_pod() -> None:
    """A non-JSON 2xx reads as status UNKNOWN: no reason to terminate a live pod (D-117)."""
    rp = FakeRunPod(status="UNKNOWN")
    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s, settings(**IDLE, gpu_guard_terminate=True), rp.client(), now=NOW
        )
    assert "nothing done" in outcome
    assert not any(c.startswith("DELETE") or c.endswith(":stop") for c in rp.calls)


async def test_guard_terminates_an_idle_pod_when_asked() -> None:
    rp = FakeRunPod(status="RUNNING")
    now = STARTED + timedelta(minutes=4)
    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s, settings(**IDLE, gpu_guard_terminate=True), rp.client(), now=now
        )
    assert outcome == "terminated the pod: idle_pc"
    assert rp.calls[-1] == "DELETE /v2/pods/pod123"
    assert not any(c.endswith(":stop") for c in rp.calls)
    assert (await pod_row()).terminated_on == now
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.stopped_by == "idle_pc" and sess.stopped_at == now


@pytest.mark.parametrize("song", ["queued", "running"])
async def test_never_stopped_or_terminated_while_a_song_is_queued_or_running(song: str) -> None:
    await add_generation(song, None)
    rp = FakeRunPod(status="RUNNING")
    st = settings(**IDLE, gpu_guard_terminate=True)
    for minutes in (4, 60, 170):  # long past the idle limit, before the session cap
        async with get_sessionmaker()() as s:
            outcome = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=minutes))
        assert outcome == "pod running; nothing to do"
    assert all(c.startswith("GET") for c in rp.calls) and rp.status == "RUNNING"


async def test_the_budget_cap_terminates_even_mid_song() -> None:
    await add_generation("running", None)
    rp = FakeRunPod(status="RUNNING")
    st = settings(**IDLE, gpu_guard_terminate=True, spend_extra_usd=19.99)
    async with get_sessionmaker()() as s:
        outcome = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=10))
    assert outcome == "terminated the pod: budget"


async def test_the_session_cap_waits_for_a_running_song_then_terminates() -> None:
    await add_generation("running", None)
    rp = FakeRunPod(status="RUNNING")
    st = settings(**IDLE, gpu_guard_terminate=True)
    async with get_sessionmaker()() as s:
        within = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=190))
    assert within == "pod running; nothing to do"
    async with get_sessionmaker()() as s:
        past = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=195))
    assert past == "terminated the pod: session_cap"


async def test_the_session_cap_does_not_wait_for_a_queued_song() -> None:
    await add_generation("queued", None)
    rp = FakeRunPod(status="RUNNING")
    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s,
            settings(**IDLE, gpu_guard_terminate=True),
            rp.client(),
            now=STARTED + timedelta(minutes=180),
        )
    assert outcome == "terminated the pod: session_cap"


async def test_a_stopped_pod_is_terminated_when_asked() -> None:
    await add_session(NOW - timedelta(minutes=20), None)
    rp = FakeRunPod(status="EXITED")
    async with get_sessionmaker()() as s:
        outcome = await guard_once(s, settings(gpu_guard_terminate=True), rp.client(), now=NOW)
    assert outcome == "pod is EXITED; closed the open session, terminated it"
    assert rp.calls[-1] == "DELETE /v2/pods/pod123"
    assert (await pod_row()).terminated_on == NOW


async def test_a_stopped_pod_is_left_alone_without_terminate() -> None:
    rp = FakeRunPod(status="EXITED")
    async with get_sessionmaker()() as s:
        outcome = await guard_once(s, settings(), rp.client(), now=NOW)
    assert outcome == "pod is EXITED"
    assert not any(c.startswith("DELETE") for c in rp.calls)


async def test_a_failed_terminate_stops_the_pod_at_once_and_is_retried() -> None:
    rp = FakeRunPod(status="RUNNING")
    rp.fail_terminate = True
    st = settings(**IDLE, gpu_guard_terminate=True)
    async with get_sessionmaker()() as s:
        outcome = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=4))
    assert outcome.startswith("stopped the pod (terminate failed:")
    assert rp.calls[-2:] == ["DELETE /v2/pods/pod123", "POST /v2/pods/pod123/action:stop"]
    assert (await pod_row()).terminated_on is None
    # The next check finds the pod stopped and terminates it.
    rp.fail_terminate = False
    async with get_sessionmaker()() as s:
        again = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=9))
    assert again == "pod is EXITED; terminated it"


async def test_the_pods_failed_own_stop_leads_to_a_terminate_when_asked() -> None:
    rp = FakeRunPod(status="RUNNING")

    async def failed() -> dict[str, Any]:
        return {"stop_failed": "runpodctl exited with 1"}

    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s,
            settings(gpu_guard_terminate=True),
            rp.client(),
            now=STARTED + timedelta(minutes=2),
            gpu_status=failed,
        )
    assert outcome == "terminated the pod: its own idle stop had failed (fallback)"


async def unknown_stopped_pod() -> datetime:
    """A pod that was stopped (not terminated) for 30 minutes before it was terminated."""
    created = NOW - timedelta(hours=2)
    terminated = NOW - timedelta(hours=1)
    async with get_sessionmaker()() as s, s.begin():
        s.add(GpuPod(pod_id="old1", created_on=created, terminated_on=terminated))
        s.add(
            GpuSession(
                pod_id="old1",
                started_at=created,
                stopped_at=created + timedelta(minutes=30),
                hourly_rate_usd=Decimal("0.89"),
                cost_usd=Decimal("0.445"),
            )
        )
    return terminated


async def test_start_refuses_while_a_charge_is_unknown_and_says_how_to_settle_it() -> None:
    await unknown_stopped_pod()
    rp = FakeRunPod()
    async with get_sessionmaker()() as s:
        out = await gpu_control.start(s, settings(), rp.client(), lambda q: True)
    assert out.code == 1
    assert "pod old1: 0.5 h stopped but not terminated, rate unknown" in out.lines[0]
    assert "STOPPED_POD_USD_PER_HOUR=0" in out.lines[-1] and "gpu.py reconcile" in out.lines[-1]
    assert not any(c.endswith(":start") for c in rp.calls)


async def test_a_stopped_pod_rate_settles_the_unknown_charge() -> None:
    await unknown_stopped_pod()
    async with get_sessionmaker()() as s:
        sp = await spend(s, settings(stopped_pod_usd_per_hour=0.0), NOW)
    assert sp.unknown == () and sp.stopped_pods == 0


async def test_a_reconcile_read_after_the_termination_covers_the_unknown_charge() -> None:
    terminated = await unknown_stopped_pod()
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            SpendReconciliation(
                provider="runpod",
                as_of=terminated - timedelta(minutes=5),  # read BEFORE the termination
                credit_start_usd=Decimal("15"),
                credit_left_usd=Decimal("14.5"),
            )
        )
    async with get_sessionmaker()() as s:
        assert (await spend(s, settings(), NOW)).unknown != ()  # not covered yet
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            SpendReconciliation(
                provider="runpod",
                as_of=terminated + timedelta(minutes=5),  # read after it: the bill includes it
                credit_start_usd=Decimal("15"),
                credit_left_usd=Decimal("14.5"),
            )
        )
    async with get_sessionmaker()() as s:
        sp = await spend(s, settings(), NOW)
    assert sp.unknown == ()
    # 0.50 billed vs 0.445 estimated: the difference shows as billed beyond the estimate.
    assert sp.unexplained == pytest.approx(0.055, abs=1e-3)


async def test_a_terminate_answered_no_such_pod_counts_as_gone() -> None:
    """Review of D-115: RunPod 404 on DELETE means it's already terminated: nothing to bill."""
    rp = FakeRunPod(status="RUNNING")
    rp.terminate_says_gone = True
    st = settings(**IDLE, gpu_guard_terminate=True)
    now = STARTED + timedelta(minutes=4)
    async with get_sessionmaker()() as s:
        outcome = await guard_once(s, st, rp.client(), now=now)
    assert outcome == "found the pod already gone: idle_pc"
    assert not any(c.endswith(":stop") for c in rp.calls)
    assert (await pod_row()).terminated_on == now
    async with get_sessionmaker()() as s:
        [sess] = list(await s.scalars(select(GpuSession)))
    assert sess.stopped_at == now


async def test_terminate_and_stop_both_failing_raise_one_clear_error() -> None:
    """Review of D-115: nothing is recorded as stopped, and the worker logs one clear line; the
    next check tries again, and the pod's own watchdog is the backstop."""
    rp = FakeRunPod(status="RUNNING")
    rp.fail_terminate = rp.fail_stop = True
    st = settings(**IDLE, gpu_guard_terminate=True)
    async with get_sessionmaker()() as s:
        with pytest.raises(RunPodError, match="terminate and stop both failed"):
            await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=4))
    async with get_sessionmaker()() as s:
        sessions = list(await s.scalars(select(GpuSession)))
    assert all(x.stopped_at is None for x in sessions)


async def test_a_failed_song_in_this_session_keeps_the_setup_grace() -> None:
    """Review of D-115: only a succeeded song ends the grace (here the 45-minute limit holds,
    not 30), while the failure itself moves the idle clock."""
    failed_at = STARTED + timedelta(minutes=5)
    await add_generation("failed", failed_at)
    rp = FakeRunPod(status="RUNNING")
    st = settings(gpu_guard_terminate=True)  # 30, and 45 until the first success
    async with get_sessionmaker()() as s:
        kept = await guard_once(s, st, rp.client(), now=failed_at + timedelta(minutes=40))
    assert kept == "pod running; nothing to do"
    async with get_sessionmaker()() as s:
        ended = await guard_once(s, st, rp.client(), now=failed_at + timedelta(minutes=45))
    assert ended == "terminated the pod: idle_pc"


async def test_the_session_limit_terminates_even_mid_song() -> None:
    """D-116: the owner's limit for the session, as strict as the budget cap."""
    await add_generation("running", None)
    rp = FakeRunPod(status="RUNNING")  # $0.89/h
    st = settings(**IDLE, gpu_guard_terminate=True, gpu_session_limit_usd=1.0)
    async with get_sessionmaker()() as s:
        under = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=60))
    assert under == "pod running; nothing to do"  # 0.89 + 0.074 < 1.00
    async with get_sessionmaker()() as s:
        over = await guard_once(s, st, rp.client(), now=STARTED + timedelta(minutes=63))
    assert over == "terminated the pod: session_limit"  # 0.934 + 0.074 >= 1.00


async def test_work_on_the_pod_keeps_an_otherwise_idle_pod(  # D-146
) -> None:
    rp = FakeRunPod(status="RUNNING")
    now = STARTED + timedelta(minutes=4)

    async def bench_running() -> dict[str, Any]:
        return {"queue": {"queued": 0, "running": 1}, "last_work_age_s": 5, "stop_failed": None}

    async with get_sessionmaker()() as s:
        outcome = await guard_once(
            s,
            settings(**IDLE, gpu_guard_terminate=True),
            rp.client(),
            now=now,
            gpu_status=bench_running,
        )
    assert outcome == "pod running; nothing to do"
    assert not any(c.startswith("DELETE") or c.endswith(":stop") for c in rp.calls)
