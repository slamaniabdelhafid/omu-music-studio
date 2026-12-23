"""Spend that RunPod's API doesn't give (D-065): network volumes from creation to deletion,
stopped-but-not-terminated pods, and the owner's reading of RunPod's billing page. Nothing here
calls RunPod."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from omu.db.models import GpuPod, GpuSession
from omu.db.session import get_sessionmaker
from omu.main import create_app
from omu.providers.registry import Providers
from omu.providers.runpod import RunPodClient, RunPodError
from omu.services import gpu_control
from omu.services.gpu_spend import guard_once, spend
from tests.integration.conftest import RecordingQueue, isolated_settings

pytestmark = pytest.mark.integration

# Session 1 as it happened (2026-10-20): the volume was created two days before the pod.
VOLUME_CREATED = datetime(2026, 10, 18, 19, 0, tzinfo=UTC)
POD_STARTED = datetime(2026, 10, 20, 17, 9, 3, tzinfo=UTC)
POD_STOPPED = datetime(2026, 10, 20, 17, 35, 2, tzinfo=UTC)
VOLUME_DELETED = datetime(2026, 10, 20, 19, 0, tzinfo=UTC)
BILL_READ = datetime(2026, 10, 20, 19, 10, tzinfo=UTC)


def settings(**kw: Any) -> Any:
    return isolated_settings(**kw)


async def session_one() -> None:
    hours = (POD_STOPPED - POD_STARTED).total_seconds() / 3600
    async with get_sessionmaker()() as s, s.begin():
        s.add(
            GpuSession(
                pod_id="q41",
                started_at=POD_STARTED,
                stopped_at=POD_STOPPED,
                hourly_rate_usd=Decimal("0.89"),
                cost_usd=Decimal(str(round(hours * 0.89, 4))),
                stopped_by="idle_pc",
            )
        )


async def volume(deleted: datetime | None = VOLUME_DELETED) -> None:
    async with get_sessionmaker()() as s:
        out = await gpu_control.record_volume(
            s, settings(), "omu-models", size_gb=50, data_center="EU-RO-1", created=VOLUME_CREATED
        )
        assert out.code == 0
        if deleted:
            assert (
                await gpu_control.record_volume(s, settings(), "omu-models", deleted=deleted)
            ).code == 0


async def test_session_one_volume_and_bill_add_up_to_what_runpod_charged() -> None:
    """The owner's $0.62: about $0.39 for the session and about $0.23 for two days of volume."""
    await session_one()
    await volume()
    async with get_sessionmaker()() as s:
        out = await gpu_control.reconcile(
            s, settings(), credit_start=15.0, credit_left=14.38, as_of=BILL_READ, note="console"
        )
        assert out.code == 0
        sp = await spend(s, settings(), BILL_READ)
    assert sp.gpu_closed == pytest.approx(0.3854, abs=1e-4)
    assert sp.volumes == pytest.approx(50 * 0.07 * 2 / 30, abs=1e-4)  # $0.2333
    assert sp.runpod + sp.unexplained == pytest.approx(0.62, abs=1e-4)  # the bill wins
    assert sp.unexplained == pytest.approx(0.62 - 0.3854 - 0.2333, abs=2e-4)
    text = "\n".join(out.lines)
    assert "Network volume omu-models (EU-RO-1): 50 GB at $0.07/GB-month = $0.117/day" in text
    assert "(deleted), 2.00 days, $0.23" in text
    assert "RunPod's billing at 2026-10-20 19:10 UTC (reported by the owner): $0.62 used" in text


async def test_a_deleted_volume_stops_accruing() -> None:
    await volume()
    async with get_sessionmaker()() as s:
        later = await spend(s, settings(), VOLUME_DELETED + timedelta(days=10))
        at = await spend(s, settings(), VOLUME_DELETED)
    assert later.volumes == at.volumes == pytest.approx(0.2333, abs=1e-4)


async def test_a_volume_not_yet_deleted_keeps_accruing_running_or_not() -> None:
    await volume(deleted=None)
    async with get_sessionmaker()() as s:
        sp = await spend(s, settings(), VOLUME_CREATED + timedelta(days=30))
        lines = await gpu_control.spend_lines(s, settings(), VOLUME_CREATED + timedelta(days=3))
    assert sp.volumes == pytest.approx(3.5, abs=1e-3)  # 50 GB x $0.07 for a month
    assert any("(still billed)" in x for x in lines)


async def test_a_bill_above_the_estimate_is_carried_into_later_spend() -> None:
    await session_one()
    async with get_sessionmaker()() as s:
        await gpu_control.reconcile(
            s, settings(), credit_start=15, credit_left=14.0, as_of=BILL_READ
        )
        sp = await spend(s, settings(), BILL_READ + timedelta(days=1))
    assert sp.unexplained == pytest.approx(1.0 - 0.3854, abs=1e-4)
    assert sp.total == pytest.approx(1.0, abs=1e-4)  # nothing else accrued since


async def test_stopped_pod_time_is_unknown_until_its_rate_is_set() -> None:
    """Never assume a stopped pod is free (D-065): without a sourced rate it's reported."""
    await session_one()
    async with get_sessionmaker()() as s:
        await gpu_control.record_pod(
            s, settings(), "q41", created=POD_STARTED, terminated=POD_STARTED + timedelta(hours=2)
        )
        unknown = await spend(s, settings(), BILL_READ)
        priced = await spend(s, settings(stopped_pod_usd_per_hour=0.01), BILL_READ)
        lines = await gpu_control.spend_lines(s, settings(), BILL_READ)
    assert unknown.stopped_pods == 0 and len(unknown.unknown) == 1
    assert "1.6 h stopped but not terminated, rate unknown" in unknown.unknown[0]
    assert any(x.startswith("Not counted, rate unknown: pod q41") for x in lines)
    assert priced.unknown == () and priced.stopped_pods == pytest.approx(
        0.01 * (2 - 26 / 60), abs=1e-3
    )


async def test_record_commands_refuse_bad_input() -> None:
    async with get_sessionmaker()() as s:
        assert (await gpu_control.record_volume(s, settings(), "v")).code == 1  # no size yet
        await gpu_control.record_volume(s, settings(), "v", size_gb=10, created=VOLUME_CREATED)
        bad = await gpu_control.record_volume(
            s, settings(), "v", deleted=VOLUME_CREATED - timedelta(days=1)
        )
        assert bad.code == 1 and "before the volume's creation" in bad.lines[0]
        assert (await gpu_control.record_pod(s, settings(), "p")).code == 1
        over = await gpu_control.reconcile(
            s, settings(), credit_start=15, credit_left=16, as_of=BILL_READ
        )
        assert over.code == 1


class Pods:
    """A fake RunPod: one pod that exists until `gone`."""

    def __init__(self) -> None:
        self.gone = False
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if request.headers.get("authorization") != "Bearer rp-test-key":
            return httpx.Response(401)
        if self.gone:
            return httpx.Response(
                404, json={"title": "Not Found", "status": 404, "detail": "no such pod"}
            )
        return httpx.Response(  # RunPod's REST API v2 shape (D-147)
            200,
            json={
                "id": "pod123",
                "name": "omu-pod",
                "status": "EXITED",
                "cost": 0.89,
                "createdAt": "2026-10-20T17:09:03.447Z",
                "startedAt": "2026-10-20T17:09:03.442Z",
            },
        )

    def client(self, key: str = "rp-test-key") -> RunPodClient:
        http = httpx.AsyncClient(
            base_url=RunPodClient.BASE, transport=httpx.MockTransport(self.handler)
        )
        return RunPodClient(key, http=http)


async def test_the_guard_records_each_pod_and_its_termination() -> None:
    rp = Pods()
    st = settings(runpod_api_key=SecretStr("rp-test-key"), runpod_pod_id="pod123")
    now = datetime(2026, 10, 20, 18, 0, tzinfo=UTC)
    async with get_sessionmaker()() as s:
        await guard_once(s, st, rp.client(), now=now)
    rp.gone = True
    async with get_sessionmaker()() as s:
        with pytest.raises(RunPodError):
            await guard_once(s, st, rp.client(), now=now + timedelta(hours=1))
    async with get_sessionmaker()() as s:
        [pod] = list(await s.scalars(select(GpuPod)))
    assert pod.created_on == datetime(2026, 10, 20, 17, 9, 3, 447000, tzinfo=UTC)
    assert pod.terminated_on == now + timedelta(hours=1) and "upper bound" in (pod.notes or "")


async def test_the_sidebar_status_asks_runpod_hourly_once_the_key_is_refused(
    providers: Providers, queue: RecordingQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    import omu.api.routes.gpu as route

    rp = Pods()
    monkeypatch.setattr(route, "RunPodClient", lambda _key: rp.client("disabled"))
    st = isolated_settings(
        personal_mode=True,
        auth_mode_setting="local",
        runpod_api_key=SecretStr("rp-test-key"),
        runpod_pod_id="pod123",
    )
    app = create_app(st, providers=providers, job_queue=queue)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        first = (await c.get("/v1/gpu")).json()
        for _ in range(3):
            again = (await c.get("/v1/gpu")).json()
    assert first["status"] == again["status"] == "unknown"
    assert "refused the key" in (again["detail"] or "")
    assert rp.calls == 1


async def test_the_sidebar_status_shows_the_idle_countdown_and_the_session_cap(
    providers: Providers, queue: RecordingQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-115 (5d): a running session reports when the guard acts and why, for the rail's note."""
    import omu.api.routes.gpu as route

    class Running(Pods):
        def handler(self, request: httpx.Request) -> httpx.Response:
            r = super().handler(request)
            return httpx.Response(200, json=r.json() | {"status": "RUNNING"})

    rp = Running()
    monkeypatch.setattr(route, "RunPodClient", lambda _key: rp.client())
    started = datetime.now(UTC) - timedelta(minutes=10)
    async with get_sessionmaker()() as s, s.begin():
        s.add(GpuSession(pod_id="pod123", started_at=started, hourly_rate_usd=Decimal("0.89")))
    st = isolated_settings(
        personal_mode=True,
        auth_mode_setting="local",
        runpod_api_key=SecretStr("rp-test-key"),
        runpod_pod_id="pod123",
        gpu_guard_terminate=True,
    )
    app = create_app(st, providers=providers, job_queue=queue)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        gpu = (await c.get("/v1/gpu")).json()
    assert gpu["status"] == "running" and gpu["terminates"] is True
    assert gpu["setup_grace"] is True and gpu["song_holds"] is False
    assert gpu["song_running"] is False and gpu["idle_stop_minutes"] == 45
    assert 34 * 60 <= gpu["idle_stop_in_s"] <= 35 * 60  # 45 minutes from the start, 10 gone
    assert 169 * 60 <= gpu["session_cap_in_s"] <= 170 * 60


async def test_a_pod_terminated_by_hand_closes_its_open_session() -> None:
    """2026-11-19: the guard couldn't see the pod (REST v1 retired), the owner terminated it in
    the console, and the session stayed open, so the estimate kept growing until recorded."""
    async with get_sessionmaker()() as s, s.begin():
        s.add(GpuSession(pod_id="q17", started_at=POD_STARTED, hourly_rate_usd=Decimal("0.69")))
    gone = POD_STARTED + timedelta(hours=2)
    async with get_sessionmaker()() as s:
        out = await gpu_control.record_pod(
            s, settings(), "q17", created=POD_STARTED, terminated=gone
        )
        assert out.code == 0
        assert any("closed its open session" in x for x in out.lines)
        sess = await s.scalar(select(GpuSession).where(GpuSession.pod_id == "q17"))
        sp = await spend(s, settings(), gone + timedelta(days=20))
    assert sess is not None and sess.stopped_at == gone and sess.stopped_by == "owner_console"
    assert float(sess.cost_usd or 0) == pytest.approx(1.38, abs=1e-3)
    assert sp.gpu_open == 0 and sp.gpu_closed == pytest.approx(1.38, abs=1e-3)


async def test_the_sidebar_status_counts_stopped_pods_it_cannot_price(
    providers: Providers, queue: RecordingQueue
) -> None:
    """UX review 2026-12-10: the pill showed a total under the cap while `session start` refused on
    an unknown charge; it now says how many stopped pods aren't priced."""
    await session_one()
    async with get_sessionmaker()() as s:
        await gpu_control.record_pod(
            s, settings(), "q41", created=POD_STARTED, terminated=POD_STARTED + timedelta(hours=2)
        )
    st = isolated_settings(personal_mode=True, auth_mode_setting="local")
    app = create_app(st, providers=providers, job_queue=queue)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        body = (await c.get("/v1/gpu")).json()
    assert body["unpriced_pods"] == 1


async def test_a_pod_is_counted_from_its_creation_even_if_the_guard_never_saw_it() -> None:
    """S1 2026-12-12 (D-168): pod n673… failed before the guard's first check; `session end` then
    recorded it created and terminated at the same minute, and its minutes were never counted."""
    created = datetime(2026, 12, 12, 16, 10, tzinfo=UTC)
    ended = created + timedelta(minutes=6)
    async with get_sessionmaker()() as s:
        await gpu_control.record_created(s, "n673", created, 0.59)
        await gpu_control.record_created(s, "n673", created, 0.59)  # a resumed session: no copy
        pods = list(await s.scalars(select(GpuPod).where(GpuPod.pod_id == "n673")))
        sessions = list(await s.scalars(select(GpuSession).where(GpuSession.pod_id == "n673")))
        assert len(pods) == 1 and pods[0].created_on == created
        assert len(sessions) == 1 and sessions[0].started_at == created
        await gpu_control.record_pod(s, settings(), "n673", terminated=ended)
        sp = await spend(s, settings(), ended + timedelta(hours=1))
    assert sp.gpu_closed == pytest.approx(0.59 * 6 / 60, abs=1e-3) and sp.gpu_open == 0


async def test_health_shows_the_guards_idle_clock_with_the_bench_counted() -> None:
    """S2 2026-12-17 (D-170): `health` showed only the pod's 30-minute clock while the guard's
    was 10 minutes. The guard's clock counts the pod's own last work (the bench isn't songs)."""
    from omu.services.gpu_control import guard_idle, guard_idle_line

    now = datetime(2026, 12, 17, 11, 38, tzinfo=UTC)
    st = settings(runpod_pod_id="okmr", gpu_idle_stop_minutes=10)
    async with get_sessionmaker()() as s:
        assert await guard_idle(s, st, {}, now) is None
        s.add(
            GpuSession(
                pod_id="okmr",
                started_at=now - timedelta(minutes=50),
                hourly_rate_usd=Decimal("0.59"),
            )
        )
        await s.commit()
        idle = await guard_idle(s, st, {"last_work_age_s": 180, "queue": {}}, now)
        busy = await guard_idle(s, st, {"last_work_age_s": 0, "queue": {"running": 1}}, now)
    assert idle is not None and idle.stop_at is not None
    # No song yet in this session: the 45-minute setup grace applies from the bench's last work.
    assert idle.grace and idle.stop_at == now - timedelta(minutes=3) + timedelta(minutes=45)
    assert "Guard idle stop (server): in 42 min" in guard_idle_line(idle, now, interval_minutes=5)
    assert busy is not None and busy.held
