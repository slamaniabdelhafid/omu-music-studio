"""RunPodClient.terminate (D-115): DELETE /v2/pods/{id}, 204 from RunPod's v2 docs (D-147); a
refusal or a missing pod raises the same RunPodError kinds as the other calls."""

from __future__ import annotations

import httpx
import pytest

from omu.providers.runpod import RunPodClient, RunPodError


def client(status: int, calls: list[str]) -> RunPodClient:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path} {request.headers.get('authorization')}")
        return httpx.Response(status)

    http = httpx.AsyncClient(base_url=RunPodClient.BASE, transport=httpx.MockTransport(handler))
    return RunPodClient("rp-key", http=http)


async def test_terminate_sends_delete_for_the_pod() -> None:
    calls: list[str] = []
    await client(204, calls).terminate("pod123")
    assert calls == ["DELETE /v2/pods/pod123 Bearer rp-key"]


@pytest.mark.parametrize(
    ("status", "kind"), [(401, "key_refused"), (404, "no_pod"), (500, "failed")]
)
async def test_terminate_failures_raise(status: int, kind: str) -> None:
    with pytest.raises(RunPodError) as exc:
        await client(status, []).terminate("pod123")
    assert exc.value.kind == kind
