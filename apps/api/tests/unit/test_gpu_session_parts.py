"""The parts `gpu.py session` is built from (D-116, step 5 part 3): .env editing without showing a
value, the session's progress file, and RunPod's stock/price, create and list calls (fake HTTP)."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from omu.providers.runpod import PodSpec, RunPodClient, RunPodError
from omu.services import env_file, session_state

# --- .env --------------------------------------------------------------------------------------


def env(tmp_path: Path, text: str) -> Path:
    p = tmp_path / ".env"
    p.write_text(text)
    p.chmod(0o600)
    return p


def test_update_replaces_in_place_appends_new_and_removes(tmp_path: Path) -> None:
    p = env(tmp_path, "A=1\nMUSIC_PROVIDER=mock\n# a comment\nOLD=x\nOLD=y\n")
    env_file.update(p, {"MUSIC_PROVIDER": "ace_step", "OLD": None, "NEW": "v"})
    assert p.read_text() == "A=1\nMUSIC_PROVIDER=ace_step\n# a comment\nNEW=v\n"


def test_a_key_set_twice_ends_up_once(tmp_path: Path) -> None:
    p = env(tmp_path, "K=1\nX=2\nK=3\n")
    env_file.update(p, {"K": "9"})
    assert p.read_text() == "K=9\nX=2\n"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_update_keeps_the_files_mode(tmp_path: Path) -> None:
    p = env(tmp_path, "A=1\n")
    env_file.update(p, {"B": "2"})
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_bad_keys_and_line_breaks_are_refused_before_anything_changes(tmp_path: Path) -> None:
    p = env(tmp_path, "A=1\n")
    with pytest.raises(ValueError, match="line break"):
        env_file.update(p, {"B": "x\nEVIL=1"})
    with pytest.raises(ValueError, match="not a valid"):
        env_file.update(p, {"bad key": "1"})
    assert p.read_text() == "A=1\n"


def test_names_has_and_read(tmp_path: Path) -> None:
    p = env(tmp_path, "# c\nA=1\nB = 2\nnot a line\n")
    assert env_file.names(p) == ["A", "B"]
    assert env_file.has(p, "A") and not env_file.has(p, "C")
    assert env_file.read(p, "B") == "2" and env_file.read(p, "C") is None


# --- the progress file -------------------------------------------------------------------------


def state() -> session_state.SessionState:
    return session_state.SessionState(
        session_id="s1",
        step="chosen",
        pod_name="omu-session-s1",
        gpu_type_id="NVIDIA GeForce RTX 4090",
        gpu_name="RTX 4090",
        cloud="SECURE",
        price_per_hr=0.903,
        limit_usd=2.0,
        created_at="2026-11-02T12:00:00Z",
    )


def test_the_progress_file_round_trips_and_holds_no_secret(tmp_path: Path) -> None:
    path = tmp_path / "gpu-session.json"
    st = state()
    st.note("chosen RTX 4090 at $0.903/h")
    session_state.save(path, st)
    again = session_state.load(path)
    assert again == st
    assert set(json.loads(path.read_text())) == {
        "session_id",
        "step",
        "pod_name",
        "gpu_type_id",
        "gpu_name",
        "cloud",
        "price_per_hr",
        "limit_usd",
        "created_at",
        "pod_id",
        "data_center",
        "history",
        "env_lines",  # D-117: a count, a hash and names, never a value
        "env_sha256",
        "env_names",
        "env_idle",
        "written_sha256",  # a hash of the session's random key, which can't be read back from it
        "mode",  # D-203: "full" or "voice"
    }  # no key field at all
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_steps_are_ordered_and_clear_moves_the_file_aside(tmp_path: Path) -> None:
    st = state()
    st.step = "setup"
    assert st.at_least("created") and not st.at_least("ready")
    path = tmp_path / "gpu-session.json"
    session_state.save(path, st)
    session_state.clear(path)
    assert session_state.load(path) is None
    assert len(list(tmp_path.glob("gpu-session-*.done.json"))) == 1


# --- RunPod: stock and price, create, list --------------------------------------------------


def client(handler: Any) -> RunPodClient:
    http = httpx.AsyncClient(base_url=RunPodClient.BASE, transport=httpx.MockTransport(handler))
    return RunPodClient("rp-key", http=http)


def spec(**kw: Any) -> PodSpec:
    base: dict[str, Any] = {
        "name": "omu-session-s1",
        "gpu_type_id": "NVIDIA GeForce RTX 4090",
        "cloud_type": "SECURE",
        "data_center_ids": ("EU-RO-1",),
        "image": "runpod/pytorch:x",
        "container_disk_gb": 90,
        "cuda_versions": ("13.0",),
        "min_download_mbps": 200,
        "env": {"OMU_GPU_API_KEY": "secret-" + "s" * 40},
        "start_cmd": ("bash", "-c", "true"),
    }
    return PodSpec(**(base | kw))


def catalog(
    gpu_id: str, name: str, availability: str, dcs: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    """RunPod's v2 GET /v2/catalog/gpus shape (D-147; list-gpu-types, read 2026-12-06)."""
    return {
        "gpus": [
            {
                "id": gpu_id,
                "name": name,
                "memory": 24,
                "secure": True,
                "community": True,
                "price": {"secure": 0.89, "community": 0.6, "serverless": 1.1},
                "availability": availability,
                "dataCenters": dcs or [],
            }
        ]
    }


async def test_offer_asks_the_v2_catalog_with_the_creation_filters_and_the_key_in_a_header() -> (
    None
):
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = request.url
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json=catalog(
                "NVIDIA GeForce RTX 4090",
                "RTX 4090",
                "HIGH",
                [{"id": "EU-RO-1", "name": "Romania", "availability": "MEDIUM"}],
            ),
        )

    offer = await client(handler).offer(
        "NVIDIA GeForce RTX 4090",
        secure=True,
        data_center_ids=("EU-RO-1",),
        cuda_versions=("13.0",),
        min_download_mbps=200,  # v2 has no download-speed filter: accepted and not sent
    )
    assert offer.available and offer.name == "RTX 4090" and offer.price_per_hr == 0.89
    assert offer.stock == "Medium"  # our data centre's stock, not the global one
    url: httpx.URL = seen["url"]
    assert (url.host, url.path) == ("api.runpod.io", "/v2/catalog/gpus")
    assert "rp-key" not in str(url)
    assert seen["auth"] == "Bearer rp-key"
    assert dict(url.params) == {
        "include": "AVAILABILITY",
        "product": "POD",
        "cloud": "SECURE",
        "count": "1",
        "cudaVersions": "13.0",
    }


@pytest.mark.parametrize("availability", ["NONE", None])
async def test_no_stock_is_not_available(availability: str | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = catalog("NVIDIA L40S", "L40S", "NONE")
        body["gpus"][0]["availability"] = availability
        return httpx.Response(200, json=body)

    offer = await client(handler).offer(
        "NVIDIA L40S",
        secure=True,
        data_center_ids=(),
        cuda_versions=("13.0",),
        min_download_mbps=None,
    )
    assert not offer.available


async def test_a_refused_catalog_question_is_explained() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"title": "Bad Request", "status": 400, "detail": "unknown cudaVersions value"},
        )

    with pytest.raises(RunPodError, match="unknown cudaVersions value"):
        await client(handler).offer(
            "x", secure=True, data_center_ids=(), cuda_versions=(), min_download_mbps=None
        )


async def test_create_sends_the_safe_settings_and_reads_the_pod() -> None:
    sent: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        assert (request.method, request.url.path) == ("POST", "/v2/pods")
        return httpx.Response(
            201,
            json={
                "id": "pod9abcd",
                "name": "omu-session-s1",
                "status": "PROVISIONING",
                "cost": 0.89,
                "dataCenterId": "EU-RO-1",
                "gpu": {"id": "NVIDIA GeForce RTX 4090", "count": 1},
            },
        )

    pod = await client(handler).create(spec())
    assert (pod.pod_id, pod.name, pod.data_center, pod.cost_per_hr) == (
        "pod9abcd",
        "omu-session-s1",
        "EU-RO-1",
        0.89,
    )
    assert sent["cloud"] == "SECURE"
    assert sent["gpu"] == {
        "id": "NVIDIA GeForce RTX 4090",
        "count": 1,
        "allowedCudaVersions": ["13.0"],
    }
    assert sent["ports"] == ["8000/http"] and sent["disk"] == 90
    assert sent["dataCenterIds"] == ["EU-RO-1"]
    # v1 fields v2 refuses (422) or no longer has: never sent.
    for gone in (
        "interruptible",
        "volumeInGb",
        "minDownloadMbps",
        "gpuTypeIds",
        "cloudType",
        "containerDiskInGb",
        "dockerStartCmd",
        "imageName",
        "computeType",
    ):
        assert gone not in sent


async def test_a_refused_create_says_what_runpod_said() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "title": "Bad Request",
                "status": 400,
                "detail": "There are no longer any instances available",
            },
        )

    with pytest.raises(RunPodError, match="no longer any instances") as exc:
        await client(handler).create(spec())
    assert exc.value.kind == "rejected"


def test_the_spec_never_shows_the_key() -> None:
    s = spec()
    assert "secret-" not in repr(s) and "secret-" not in str(s)


async def test_pods_lists_names_from_the_v2_wrapper() -> None:
    rows = [
        {"id": "a", "name": "omu-session-s1", "status": "RUNNING"},
        {"id": "b", "name": "other", "status": "EXITED"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"pods": rows, "pagination": {"nextCursor": None, "hasNextPage": False}}
        )

    pods = await client(handler).pods()
    assert [(p.pod_id, p.name, p.status) for p in pods] == [
        ("a", "omu-session-s1", "RUNNING"),
        ("b", "other", "EXITED"),
    ]
