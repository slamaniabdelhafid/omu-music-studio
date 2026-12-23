"""RunPod's REST API v2 (D-147). v1 (https://rest.runpod.io/v1) is retired: RunPod's docs give
2026-11-15, and from the server the host no longer resolves (NXDOMAIN, owner, 2026-12-06).

The fixtures are RunPod's own documented examples (docs.runpod.io/api-reference-v2, read
2026-12-06): get-a-pod, list-pods, list-gpu-types, the RFC 9457 error body."""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omu.providers.runpod import PodSpec, RunPodClient, RunPodError

FIX = Path(__file__).parent / "fixtures"
POD: dict[str, Any] = json.loads((FIX / "runpod_v2_pod.json").read_text(encoding="utf-8"))["pod"]
GPUS: dict[str, Any] = json.loads((FIX / "runpod_v2_gpus.json").read_text(encoding="utf-8"))
NOT_FOUND = json.loads((FIX / "runpod_v2_not_found.json").read_text(encoding="utf-8"))["body"]
KEY = "rp-test-key"


class Fake:
    def __init__(self, respond: Any) -> None:
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        out: httpx.Response = self.respond(request)
        return out

    def client(self) -> RunPodClient:
        async def no_sleep(_s: float) -> None:
            return None

        http = httpx.AsyncClient(
            base_url=RunPodClient.BASE, transport=httpx.MockTransport(self.handler)
        )
        return RunPodClient(KEY, http=http, sleep=no_sleep)

    def calls(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests]


def pod(**over: Any) -> dict[str, Any]:
    p = copy.deepcopy(POD)
    p.update(over)
    return p


def test_the_base_is_v2_on_api_runpod_io() -> None:
    assert RunPodClient.BASE == "https://api.runpod.io/v2"
    assert not hasattr(RunPodClient, "GRAPHQL")  # GraphQL is no longer used


async def test_one_pod_is_read_from_its_documented_shape() -> None:
    fake = Fake(lambda r: httpx.Response(200, json=POD))
    state = await fake.client().pod("7h9k2m4n6p")
    assert fake.calls() == ["GET /v2/pods/7h9k2m4n6p"]
    req = fake.requests[0]
    assert req.headers["authorization"] == f"Bearer {KEY}" and KEY not in str(req.url)
    assert state.pod_id == "7h9k2m4n6p" and state.name == "pytorch-training"
    assert state.status == "RUNNING" and state.running
    assert state.cost_per_hr == 0.44
    assert (
        state.last_started_at is not None
        and state.last_started_at.isoformat() == "2026-06-01T12:02:00+00:00"
    )
    assert (
        state.created_at is not None and state.created_at.isoformat() == "2026-06-01T12:00:00+00:00"
    )
    assert state.gpu == "NVIDIA GeForce RTX 4090" and state.data_center == "US-KS-2"


@pytest.mark.parametrize(
    ("status", "alive"),
    [
        ("PROVISIONING", True),  # created, still starting: the guard must never take it for stopped
        ("STARTING", True),
        ("RUNNING", True),
        ("EXITED", False),
        ("ERROR", False),
        ("TERMINATED", False),
    ],
)
async def test_v2_reports_the_real_state_and_a_starting_pod_counts_as_alive(
    status: str, alive: bool
) -> None:
    state = (
        await Fake(lambda r: httpx.Response(200, json=pod(status=status))).client().pod("x1234567")
    )
    assert state.status == status and state.running is alive


async def test_a_pod_without_a_status_reads_as_unknown() -> None:
    body = {k: v for k, v in POD.items() if k != "status"}
    state = await Fake(lambda r: httpx.Response(200, json=body)).client().pod("x1234567")
    assert state.status == "UNKNOWN" and not state.running


async def test_the_pod_list_follows_the_cursor() -> None:
    def respond(r: httpx.Request) -> httpx.Response:
        if r.url.params.get("cursor") == "c2":
            return httpx.Response(
                200,
                json={
                    "pods": [pod(id="b2345678", name="omu-session-x", status="EXITED")],
                    "pagination": {"nextCursor": None, "hasNextPage": False},
                },
            )
        return httpx.Response(
            200, json={"pods": [POD], "pagination": {"nextCursor": "c2", "hasNextPage": True}}
        )

    fake = Fake(respond)
    pods = await fake.client().pods()
    assert [p.pod_id for p in pods] == ["7h9k2m4n6p", "b2345678"]
    assert all(r.url.path == "/v2/pods" for r in fake.requests) and len(fake.requests) == 2


async def test_an_unreadable_pod_list_is_never_read_as_no_pods() -> None:
    with pytest.raises(RunPodError):
        await Fake(lambda r: httpx.Response(200, content=b"<html>")).client().pods()


def spec() -> PodSpec:
    return PodSpec(
        name="omu-session-20261206-120000",
        gpu_type_id="NVIDIA GeForce RTX 4090",
        cloud_type="SECURE",
        data_center_ids=("EU-RO-1", "EU-CZ-1"),
        image="runpod/pytorch:1.4.0-cu1281-torch280-ubuntu2404",
        container_disk_gb=90,
        cuda_versions=("13.0",),
        min_download_mbps=200,
        env={"OMU_GPU_API_KEY": "k" * 64, "OMU_BOOTSTRAP": "b64"},
        start_cmd=("bash", "-c", "echo hi"),
    )


async def test_create_sends_the_v2_nested_body() -> None:
    fake = Fake(lambda r: httpx.Response(201, json=pod(id="new12345", status="PROVISIONING")))
    state = await fake.client().create(spec())
    assert fake.calls() == ["POST /v2/pods"]
    body = json.loads(fake.requests[0].content)
    assert body == {
        "name": "omu-session-20261206-120000",
        "image": "runpod/pytorch:1.4.0-cu1281-torch280-ubuntu2404",
        "cloud": "SECURE",
        "gpu": {"id": "NVIDIA GeForce RTX 4090", "count": 1, "allowedCudaVersions": ["13.0"]},
        "dataCenterIds": ["EU-RO-1", "EU-CZ-1"],
        "disk": 90,
        "ports": ["8000/http"],
        "env": {"OMU_GPU_API_KEY": "k" * 64, "OMU_BOOTSTRAP": "b64"},
        "cmd": ["bash", "-c", "echo hi"],
    }
    assert state.pod_id == "new12345" and state.running  # provisioning counts as alive
    assert "k" * 64 not in repr(spec())


async def test_a_queued_create_is_reported_as_unclear() -> None:
    """202 means RunPod queued it (we never ask for a queue): a pod may appear later, so the
    session looks it up by name instead of assuming nothing exists."""
    fake = Fake(
        lambda r: httpx.Response(202, json={"id": "q1"}, headers={"Location": "/v2/queued-pods/q1"})
    )
    with pytest.raises(RunPodError) as exc:
        await fake.client().create(spec())
    assert exc.value.kind == "unclear"


@pytest.mark.parametrize(("method", "action"), [("start", "start"), ("stop", "stop")])
async def test_start_and_stop_are_actions(method: str, action: str) -> None:
    fake = Fake(lambda r: httpx.Response(200, json=POD))
    await getattr(fake.client(), method)("7h9k2m4n6p")
    assert fake.calls() == ["POST /v2/pods/7h9k2m4n6p/action"]
    assert json.loads(fake.requests[0].content) == {"action": action}


async def test_terminate_is_a_delete_answered_204() -> None:
    fake = Fake(lambda r: httpx.Response(204))
    await fake.client().terminate("7h9k2m4n6p")
    assert fake.calls() == ["DELETE /v2/pods/7h9k2m4n6p"]


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (404, NOT_FOUND, "no_pod"),
        (
            401,
            {"title": "Unauthorized", "status": 401, "detail": "missing bearer token"},
            "key_refused",
        ),
        (403, {"title": "Forbidden", "status": 403, "detail": "access denied"}, "key_refused"),
        (
            409,
            {"title": "Conflict", "status": 409, "detail": "invalid action for status"},
            "rejected",
        ),
        (429, {"title": "Too Many Requests", "status": 429, "detail": "slow down"}, "failed"),
    ],
)
async def test_problem_json_errors_map_to_the_guards_kinds(
    status: int, body: dict[str, Any], kind: str
) -> None:
    fake = Fake(
        lambda r: httpx.Response(
            status, json=body, headers={"content-type": "application/problem+json"}
        )
    )
    with pytest.raises(RunPodError) as exc:
        await fake.client().stop("7h9k2m4n6p")
    assert exc.value.kind == kind
    if kind == "rejected":
        assert "invalid action for status" in str(exc.value)  # RunPod's detail reaches the owner


async def test_the_offer_comes_from_the_v2_catalog() -> None:
    fake = Fake(lambda r: httpx.Response(200, json=GPUS))
    offer = await fake.client().offer(
        "NVIDIA GeForce RTX 4090",
        secure=True,
        data_center_ids=(),
        cuda_versions=("13.0",),
        min_download_mbps=200,
    )
    req = fake.requests[0]
    assert (req.method, req.url.path) == ("GET", "/v2/catalog/gpus")
    params = dict(req.url.params)
    assert params == {
        "include": "AVAILABILITY",
        "product": "POD",
        "cloud": "SECURE",
        "count": "1",
        "cudaVersions": "13.0",
    }
    assert KEY not in str(req.url)
    assert (offer.name, offer.memory_gb, offer.price_per_hr, offer.stock) == (
        "RTX 4090",
        24,
        0.44,
        "High",
    )
    assert offer.available


async def test_the_offer_looks_only_at_our_data_centres() -> None:
    gpus = copy.deepcopy(GPUS)
    gpus["gpus"][0]["dataCenters"] = [
        {"id": "US-KS-2", "name": "US Kansas 2", "availability": "HIGH"},
        {"id": "EU-RO-1", "name": "EU Romania 1", "availability": "LOW"},
    ]
    client = Fake(lambda r: httpx.Response(200, json=gpus)).client()
    offer = await client.offer(
        "NVIDIA GeForce RTX 4090",
        secure=True,
        data_center_ids=("EU-RO-1", "EU-CZ-1"),
        cuda_versions=("13.0",),
        min_download_mbps=None,
    )
    assert offer.stock == "Low" and offer.available
    none = await client.offer(
        "NVIDIA GeForce RTX 4090",
        secure=True,
        data_center_ids=("EU-SE-1",),
        cuda_versions=("13.0",),
        min_download_mbps=None,
    )
    assert none.stock is None and not none.available


async def test_community_cloud_uses_the_community_price() -> None:
    client = Fake(lambda r: httpx.Response(200, json=GPUS)).client()
    offer = await client.offer(
        "NVIDIA GeForce RTX 4090",
        secure=False,
        data_center_ids=(),
        cuda_versions=(),
        min_download_mbps=None,
    )
    assert offer.price_per_hr == 0.31


async def test_a_gpu_with_no_stock_is_not_available() -> None:
    gpus = copy.deepcopy(GPUS)
    gpus["gpus"][0]["availability"] = "NONE"
    client = Fake(lambda r: httpx.Response(200, json=gpus)).client()
    offer = await client.offer(
        "NVIDIA GeForce RTX 4090",
        secure=True,
        data_center_ids=(),
        cuda_versions=(),
        min_download_mbps=None,
    )
    assert not offer.available


async def test_an_unknown_gpu_is_not_offered() -> None:
    client = Fake(lambda r: httpx.Response(200, json=GPUS)).client()
    offer = await client.offer(
        "NVIDIA L40S", secure=True, data_center_ids=(), cuda_versions=(), min_download_mbps=None
    )
    assert offer.price_per_hr is None and not offer.available


async def test_a_cuda_floor_is_asked_as_a_minimum_not_an_exact_version() -> None:
    """RunPod matches cudaVersions exactly; minCudaVersion is a numeric floor (its v2 reference,
    read 2026-12-12). The two are mutually exclusive, so only the floor is sent."""
    fake = Fake(lambda r: httpx.Response(200, json=GPUS))
    await fake.client().offer(
        "NVIDIA GeForce RTX 4090",
        secure=True,
        data_center_ids=(),
        cuda_versions=(),
        min_download_mbps=None,
        min_cuda_version="13.0",
    )
    params = dict(fake.requests[0].url.params)
    assert params["minCudaVersion"] == "13.0" and "cudaVersions" not in params


async def test_create_sends_the_cuda_floor_and_no_exact_list() -> None:
    fake = Fake(lambda r: httpx.Response(201, json=pod(id="new12345", status="PROVISIONING")))
    floor = dataclasses.replace(spec(), cuda_versions=(), min_cuda_version="13.0")
    await fake.client().create(floor)
    gpu = json.loads(fake.requests[0].content)["gpu"]
    assert gpu == {"id": "NVIDIA GeForce RTX 4090", "count": 1, "minCudaVersion": "13.0"}
