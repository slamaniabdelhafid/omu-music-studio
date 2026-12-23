"""omu-gpu's generate job against a fake ACE-Step (D-145): the requested model, the reference file,
and ACE-Step's own report of what it used, kept as a second output."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from omu_gpu import backends
from omu_gpu.backends import GpuBackend
from omu_gpu.config import Settings
from omu_gpu.jobs import Job

RESULT = {
    "file": "/v1/audio?path=x.flac",
    "dit_model": "acestep-v15-turbo",
    "lm_model": "acestep-5Hz-lm-1.7B",
    "prompt": "the caption ACE-Step used",
    "metas": {"bpm": 106, "keyscale": "C minor", "vocal_language": "ar"},
    "cot_caption": "",
    "seed_value": "7",
}


class FakeAceStep:
    def __init__(self) -> None:
        self.forms: list[bytes] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/release_task":
            self.forms.append(request.content)
            return httpx.Response(200, json={"data": {"task_id": "t1"}})
        if request.url.path == "/query_result":
            item = {"status": 1, "result": json.dumps([RESULT])}
            return httpx.Response(200, json={"data": [item]})
        if request.url.path == "/health":
            loaded = {"loaded_model": "acestep-v15-turbo", "loaded_lm_model": "acestep-5Hz-lm-1.7B"}
            return httpx.Response(200, json={"data": {"status": "ok", **loaded}, "code": 200})
        return httpx.Response(200, content=b"fLaC-audio")


@pytest.fixture
def ace(monkeypatch: pytest.MonkeyPatch) -> FakeAceStep:
    fake = FakeAceStep()
    real = httpx.AsyncClient

    def factory(**kw: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(fake.handler), **kw)

    monkeypatch.setattr(backends.httpx, "AsyncClient", factory)

    async def no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(backends.asyncio, "sleep", no_sleep)
    return fake


def _field(body: bytes, name: str) -> str | None:
    """A form field's value, whether httpx sent it URL-encoded or as multipart."""
    from urllib.parse import parse_qs

    crlf = bytes([13, 10])
    marker = f'name="{name}"'.encode() + crlf + crlf
    if marker in body:
        return body.split(marker, 1)[1].split(crlf, 1)[0].decode()
    values = parse_qs(body.decode(errors="replace")).get(name)
    return values[0] if values else None


def _run(tmp_path: Path, params: dict[str, Any], inputs: dict[str, Path]) -> list[Path]:
    backend = GpuBackend(Settings(api_key="k" * 40, acestep_model="acestep-v15-xl-turbo"))
    job = Job(id="a" * 32, kind="generate", params=params, inputs={}, idempotency_key="key-12345")
    out = tmp_path / "out"
    out.mkdir()
    return asyncio.run(backend.run(job, inputs, out, asyncio.Event()))


def test_the_servers_model_name_is_sent(tmp_path: Path, ace: FakeAceStep) -> None:
    _run(tmp_path, {"caption": "c", "dit_model": "acestep-v15-xl-sft"}, {})
    assert _field(ace.forms[0], "model") == "acestep-v15-xl-sft"


def test_without_one_the_pods_own_setting_is_used(tmp_path: Path, ace: FakeAceStep) -> None:
    _run(tmp_path, {"caption": "c"}, {})
    assert _field(ace.forms[0], "model") == "acestep-v15-xl-turbo"


def test_the_reference_goes_up_as_a_named_flac(tmp_path: Path, ace: FakeAceStep) -> None:
    ref = tmp_path / ("b" * 64)  # blobs are stored under their sha256, with no extension
    ref.write_bytes(b"fLaC-reference")
    _run(tmp_path, {"caption": "c"}, {"reference": ref})
    body = ace.forms[0]
    assert b'name="reference_audio"; filename="reference.flac"' in body
    assert b"fLaC-reference" in body


def test_ace_steps_report_is_kept_beside_the_take(tmp_path: Path, ace: FakeAceStep) -> None:
    outputs = _run(tmp_path, {"caption": "c"}, {})
    assert [p.name for p in outputs] == ["take.flac", "acestep.json"]
    report = json.loads(outputs[1].read_text())
    assert report["dit_model"] == "acestep-v15-turbo"
    assert report["prompt"] == "the caption ACE-Step used"
    assert report["metas"]["vocal_language"] == "ar"
    assert "file" not in report  # a path on the pod, never needed by the server


def test_a_batched_call_lands_one_file_per_seed(
    tmp_path: Path, ace: FakeAceStep, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-146, the A/B test's batch arm: one ACE-Step call with batch_size 3 and three seeds."""
    batched = dict(RESULT, audio_paths=["/v1/audio?path=a", "/v1/audio?path=b", "/v1/audio?path=c"])
    monkeypatch.setitem(globals(), "RESULT", batched)
    outputs = _run(tmp_path, {"caption": "c", "batch_size": 3, "seeds": [1111, 2222, 3333]}, {})
    assert [p.name for p in outputs] == [
        "take_1.flac",
        "take_2.flac",
        "take_3.flac",
        "acestep.json",
    ]
    assert _field(ace.forms[0], "batch_size") == "3"
    assert _field(ace.forms[0], "seed") == "1111,2222,3333"


def test_ace_steps_loaded_model_is_read_from_its_health(tmp_path: Path, ace: FakeAceStep) -> None:
    backend = GpuBackend(Settings(api_key="k" * 40))
    loaded = asyncio.run(backend.loaded_models())
    assert loaded == {"loaded_model": "acestep-v15-turbo", "loaded_lm_model": "acestep-5Hz-lm-1.7B"}
