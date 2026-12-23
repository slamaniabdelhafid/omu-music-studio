"""When RunPod can't be resolved or reached (2026-11-19: rest.runpod.io no longer resolved, because
RunPod had retired REST v1, D-147), OMU must say so plainly, try again briefly, never report the
pod as fine, and never create a pod the guard couldn't protect (D-141)."""

from __future__ import annotations

import socket
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from omu.providers import runpod as runpod_mod
from omu.providers.runpod import PodSpec, RunPodClient, RunPodError
from omu.services import gpu_control, gpu_session
from tests.unit.test_gpu_session import GO, World, w  # noqa: F401  (w: the fixture)

DNS = "[Errno -2] Name or service not known"


def dns_error(request: httpx.Request) -> httpx.ConnectError:
    exc = httpx.ConnectError(DNS, request=request)
    exc.__cause__ = socket.gaierror(-2, "Name or service not known")
    return exc


def client(handler: Any, slept: list[float] | None = None) -> RunPodClient:
    async def sleep(s: float) -> None:
        if slept is not None:
            slept.append(s)

    http = httpx.AsyncClient(base_url=RunPodClient.BASE, transport=httpx.MockTransport(handler))
    return RunPodClient("rp-key", http=http, sleep=sleep)


POD = {"id": "pod123", "name": "p", "status": "RUNNING", "cost": 0.89}  # v2 (D-147)


# --- (a) a clear message ------------------------------------------------------------------------


async def test_a_dns_failure_names_the_host_and_says_the_pod_is_unprotected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise dns_error(request)

    with pytest.raises(RunPodError) as exc:
        await client(handler).pod("pod123")
    msg = str(exc.value)
    assert exc.value.kind == "unreachable"
    assert "cannot resolve api.runpod.io" in msg
    # 2026-11-19 was rest.runpod.io retired (D-147), not the server's DNS: the message allows both.
    assert "or the host no longer exists" in msg
    assert "the guard cannot see or stop the pod" in msg
    assert "terminate" in msg and "RunPod console" in msg


async def test_a_refused_connection_names_the_host_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(RunPodError) as exc:
        await client(handler).pod("pod123")
    assert "cannot reach api.runpod.io" in str(exc.value)
    assert "the guard cannot see or stop the pod" in str(exc.value)


async def test_the_gpu_catalog_names_the_host_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise dns_error(request)

    with pytest.raises(RunPodError) as exc:
        await client(handler).offer(
            "NVIDIA GeForce RTX 4090",
            secure=True,
            data_center_ids=(),
            cuda_versions=(),
            min_download_mbps=None,
        )
    assert "cannot resolve api.runpod.io" in str(exc.value)


# --- (b) a short retry with backoff -----------------------------------------------------------


async def test_a_brief_outage_is_retried_with_backoff() -> None:
    calls: list[str] = []
    slept: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if len(calls) < 3:
            raise dns_error(request)
        return httpx.Response(200, json=POD)

    pod = await client(handler, slept).pod("pod123")
    assert pod.running and len(calls) == 3
    assert slept == list(runpod_mod.RETRY_DELAYS_S) and slept == sorted(slept)  # growing waits


async def test_it_gives_up_after_the_short_retry() -> None:
    calls: list[str] = []
    slept: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        raise dns_error(request)

    with pytest.raises(RunPodError):
        await client(handler, slept).pod("pod123")
    assert len(calls) == len(runpod_mod.RETRY_DELAYS_S) + 1
    assert sum(slept) <= 5  # short: the guard runs every 5 minutes anyway


async def test_a_create_that_may_have_arrived_is_never_sent_twice() -> None:
    # A read timeout on POST /pods means RunPod may have created the pod: a retry could make two.
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        raise httpx.ReadTimeout("timed out", request=request)

    spec = PodSpec(
        name="omu-session-x",
        gpu_type_id="NVIDIA GeForce RTX 4090",
        cloud_type="SECURE",
        data_center_ids=(),
        image="img",
        container_disk_gb=90,
        cuda_versions=(),
        min_download_mbps=None,
        env={},
        start_cmd=("x",),
    )
    with pytest.raises(RunPodError):
        await client(handler).create(spec)
    assert calls == ["POST"]


async def test_a_create_that_never_connected_is_retried() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if len(calls) == 1:
            raise dns_error(request)
        return httpx.Response(
            201, json={"id": "pod9abcd", "name": "omu-session-x", "status": "PROVISIONING"}
        )

    spec = PodSpec(
        name="omu-session-x",
        gpu_type_id="NVIDIA GeForce RTX 4090",
        cloud_type="SECURE",
        data_center_ids=(),
        image="img",
        container_disk_gb=90,
        cuda_versions=(),
        min_download_mbps=None,
        env={},
        start_cmd=("x",),
    )
    pod = await client(handler).create(spec)
    assert pod.pod_id == "pod9abcd" and calls == ["POST", "POST"]


# --- (c) never "fine" when RunPod can't be reached ---------------------------------------------


UNREACHABLE = RunPodError(
    "cannot resolve api.runpod.io (DNS): the guard cannot see or stop the pod; "
    "terminate it in the RunPod console if one is running",
    "unreachable",
)


class Unreachable:
    async def pod(self, pod_id: str) -> Any:
        raise UNREACHABLE


async def test_gpu_status_says_unprotected_when_runpod_cant_be_reached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_spend(*_a: Any, **_k: Any) -> list[str]:
        return ["Spent $4.37 of $20.00"]

    monkeypatch.setattr(gpu_control, "spend_lines", no_spend)
    monkeypatch.setattr(gpu_control, "not_configured", lambda _s: [])
    settings = SimpleNamespace(runpod_pod_id="q171njhudi2dc4")
    out = await gpu_control.status(None, settings, Unreachable())  # type: ignore[arg-type]
    assert out.code != 0
    assert out.lines[0].startswith("UNPROTECTED")
    assert "cannot see or stop the pod" in out.lines[0]
    assert not any(line.startswith("Pod ") for line in out.lines)  # the healthy head line


async def test_the_guard_reports_unprotected_not_a_blip(monkeypatch: pytest.MonkeyPatch) -> None:
    from omu.worker import main as worker_main

    monkeypatch.setattr(runpod_mod, "RunPodClient", lambda _key: Unreachable())

    class NoSession:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_a: Any) -> None:
            return None

    settings = SimpleNamespace(
        gpu_guard_enabled=True,
        runpod_api_key=SecretStr("rp-key"),
        runpod_pod_id="q171njhudi2dc4",
        ace_step_base_url="",
        ace_step_api_key=SecretStr(""),
    )
    ctx: dict[str, Any] = {"settings": settings, "sessionmaker": NoSession}
    for _ in range(3):  # every check says so; it is never paused like a lasting error
        outcome = await worker_main.gpu_guard(ctx)
        assert outcome.startswith("UNPROTECTED")
        assert "cannot see or stop the pod" in outcome


# --- (d) no new pod while RunPod can't be reached ----------------------------------------------


async def test_start_explains_why_it_wont_create_when_runpod_is_unreachable(w: World) -> None:  # noqa: F811
    w.runpod.pods_fail = True
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "the guard couldn't protect it" in w.text()
    assert "create" not in w.runpod.calls


async def test_start_checks_runpod_again_right_before_creating(w: World) -> None:  # noqa: F811
    # Reachable for the first checks, gone by the time the owner typed 'start'.
    real_offer = w.runpod.offer

    async def offer_then_lose_dns(gpu_type_id: str, **kw: Any) -> Any:
        o = await real_offer(gpu_type_id, **kw)
        w.runpod.pods_fail = True
        return o

    w.runpod.offer = offer_then_lose_dns  # type: ignore[method-assign]
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 1
    assert "create" not in w.runpod.calls
    assert "Nothing was created" in w.text()
    assert "the guard couldn't protect it" in w.text()
