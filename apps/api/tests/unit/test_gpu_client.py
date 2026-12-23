"""The PC's GPU client and providers (D-058) against a fake omu-gpu host with the same API.
The fake can misbehave: 524s like RunPod's proxy, dropped chunks, corrupted downloads."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from omu.providers.gpu import (
    AceStepMusicGenerator,
    GpuClient,
    GpuJobFailed,
    GpuStemSeparator,
    GpuTranscriber,
    GpuUnavailable,
    SpoolWriteError,
)
from omu.providers.music import MusicRequest

KEY = "g" * 40


class FakeHost:
    def __init__(self) -> None:
        self.blobs: dict[str, bytearray] = {}
        self.jobs: dict[str, dict[str, Any]] = {}
        self.by_key: dict[str, str] = {}
        self.log: list[str] = []
        self.fail_next: list[int] = []  # statuses to return before handling, one per request
        self.corrupt = False
        self.polls_before_done = 1
        self.job_status = "succeeded"
        self.outputs: dict[str, bytes] = {"take.flac": b"fLaC" + b"\x01" * 50_000}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.log.append(f"{method} {path}")
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return httpx.Response(401)
        if self.fail_next:
            return httpx.Response(self.fail_next.pop(0))
        if m := re.fullmatch(r"/v1/blobs/(\w+)", path):
            sha = m.group(1)
            have = self.blobs.get(sha)
            if method == "HEAD":
                if have is None:
                    return httpx.Response(404)
                done = hashlib.sha256(have).hexdigest() == sha
                return httpx.Response(
                    200,
                    headers={"Upload-Offset": str(len(have)), "Upload-Complete": str(done).lower()},
                )
            start = int(request.headers["content-range"].split()[1].split("-")[0])
            buf = self.blobs.setdefault(sha, bytearray())
            if start != len(buf):
                return httpx.Response(409)
            buf += request.content
            return httpx.Response(200, json={"received": len(buf)})
        if path == "/v1/jobs" and method == "POST":
            body = json.loads(request.content)
            if body["idempotency_key"] in self.by_key:
                return httpx.Response(202, json=self.public(self.by_key[body["idempotency_key"]]))
            jid = uuid.uuid4().hex
            self.jobs[jid] = {"body": body, "polls": 0, "status": "queued"}
            self.by_key[body["idempotency_key"]] = jid
            return httpx.Response(202, json=self.public(jid))
        if m := re.fullmatch(r"/v1/jobs/(\w+)", path):
            jid = m.group(1)
            if method == "DELETE":  # like omu-gpu: the job and its idempotency key go
                self.jobs.pop(jid, None)
                self.by_key = {k: v for k, v in self.by_key.items() if v != jid}
                return httpx.Response(204)
            job = self.jobs[jid]
            job["polls"] += 1
            if job["status"] == "queued" and job["polls"] > self.polls_before_done:
                job["status"] = self.job_status
            return httpx.Response(200, json=self.public(jid))
        if m := re.fullmatch(r"/v1/jobs/(\w+)/cancel", path):
            self.jobs[m.group(1)]["status"] = "cancelled"
            return httpx.Response(200, json=self.public(m.group(1)))
        if m := re.fullmatch(r"/v1/jobs/(\w+)/outputs/(.+)", path):
            data = self.outputs[m.group(2)]
            a, b = request.headers["range"].removeprefix("bytes=").split("-")
            chunk = data[int(a) : int(b) + 1]
            if self.corrupt:
                chunk = b"X" * len(chunk)
            return httpx.Response(206, content=chunk)
        return httpx.Response(404)

    def public(self, jid: str) -> dict[str, Any]:
        job = self.jobs[jid]
        outs = [
            {"name": n, "bytes": len(d), "sha256": hashlib.sha256(d).hexdigest(), "duration_s": 3.0}
            for n, d in self.outputs.items()
        ]
        return {
            "id": jid,
            "status": job["status"],
            "error": "boom" if job["status"] == "failed" else None,
            "gpu_seconds": 4.2,
            "outputs": outs if job["status"] == "succeeded" else [],
        }


def client(host: FakeHost, **kw: Any) -> GpuClient:
    http = httpx.AsyncClient(
        base_url="https://gpu.test", transport=httpx.MockTransport(host.handler)
    )
    defaults: dict[str, Any] = {
        "poll_s": 0.0,
        "backoff_s": 0.0,
        "chunk_bytes": 16_384,
        "spool_dir": Path(tempfile.mkdtemp(prefix="omu-spool-")),
    }
    return GpuClient("https://gpu.test", KEY, http=http, **(defaults | kw))


REQUEST = MusicRequest(
    style_tags=["chaabi-pop", "mandole"],
    lyrics=None,
    duration_s=150,
    bpm=96,
    key="A minor",
    seed=11,
    structure=[
        {"name": "Verse 1", "kind": "verse", "lyrics": "كنتي فبالي"},
        {"name": "Intro", "kind": "intro"},
    ],
)


async def test_generation_round_trip_deletes_the_host_copy_after_verifying() -> None:
    host = FakeHost()
    gen = AceStepMusicGenerator(client(host), dit_model="acestep-v15-xl-turbo")
    audio = await gen.generate(REQUEST)
    assert audio.data == host.outputs["take.flac"] and audio.content_type == "audio/flac"
    assert audio.meta["gpu_seconds"] == 4.2 and audio.duration_s == 3.0
    assert any(e.startswith("POST /v1/jobs") for e in host.log)
    assert not host.jobs  # deleted on the host after the verified download
    assert any(e.startswith("DELETE /v1/jobs/") for e in host.log)


async def test_params_follow_ace_steps_fields() -> None:
    host = FakeHost()
    seen: list[dict[str, Any]] = []
    original = host.handler

    def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/jobs" and request.method == "POST":
            seen.append(json.loads(request.content))
        return original(request)

    http = httpx.AsyncClient(base_url="https://gpu.test", transport=httpx.MockTransport(spy))
    gen = AceStepMusicGenerator(
        GpuClient("https://gpu.test", KEY, http=http, poll_s=0, spool_dir=Path(tempfile.mkdtemp())),
        dit_model="m",
    )
    await gen.generate(REQUEST)
    params = seen[0]["params"]
    assert params["caption"] == "chaabi-pop, mandole"
    # Standard ACE-Step tags (D-142), every section in order; the free-form name never travels.
    assert params["lyrics"] == "[Verse]\nكنتي فبالي\n\n[Intro]"
    assert (params["bpm"], params["key"], params["seed"], params["duration_s"]) == (
        96,
        "A minor",
        11,
        150,
    )
    # The same take retried sends the same idempotency key, so it never runs twice.
    await gen.generate(REQUEST)
    assert seen[0]["idempotency_key"] == seen[1]["idempotency_key"]
    assert "vocal_language" not in params  # no language chosen: ACE-Step detects it
    # A chosen language reaches ACE-Step as its vocal_language code (D-126).
    from dataclasses import replace

    await gen.generate(replace(REQUEST, language="pt"))
    assert seen[-1]["params"]["vocal_language"] == "pt"


async def test_proxy_524s_and_a_dropped_upload_are_retried_and_resumed() -> None:
    host = FakeHost()
    gpu = client(host)
    data = bytes(range(256)) * 300  # 76.8 kB, 5 chunks of 16 kB
    sha = hashlib.sha256(data).hexdigest()
    # Pretend the first two chunks already arrived before the connection dropped.
    host.blobs[sha] = bytearray(data[:32_768])
    host.fail_next = [524]  # the proxy times out once
    assert await gpu.upload(data) == sha
    assert bytes(host.blobs[sha]) == data
    puts = [e for e in host.log if e.startswith("PUT")]
    assert len(puts) == 3  # only the missing chunks were sent


async def test_a_download_corrupted_every_time_is_refused() -> None:
    host = FakeHost()
    host.corrupt = True
    with pytest.raises(GpuJobFailed, match="could not be landed intact"):
        await AceStepMusicGenerator(client(host), dit_model="m").generate(REQUEST)
    assert deletes(host) == []  # and the host keeps its copy


async def test_a_failed_job_is_reported_and_cleaned_up() -> None:
    host = FakeHost()
    host.job_status = "failed"
    with pytest.raises(GpuJobFailed, match="failed: boom"):
        await AceStepMusicGenerator(client(host), dit_model="m").generate(REQUEST)
    assert not host.jobs


async def test_a_cancelled_take_cancels_its_job_on_the_host() -> None:
    host = FakeHost()
    host.polls_before_done = 10_000
    gpu = client(host, poll_s=0.01)
    task = asyncio.create_task(AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST))
    await asyncio.sleep(0.05)
    task.cancel()  # what TaskGroup does when a sibling take fails
    with pytest.raises(asyncio.CancelledError):
        await task
    [job] = host.jobs.values()
    assert job["status"] == "cancelled"


async def test_a_job_that_runs_too_long_is_cancelled() -> None:
    host = FakeHost()
    host.polls_before_done = 10_000
    gpu = client(host, poll_s=0.01, job_timeout_s=0.05)
    with pytest.raises(TimeoutError):
        await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)
    assert [j["status"] for j in host.jobs.values()] == ["cancelled"]


async def test_a_stopped_pod_says_so() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    http = httpx.AsyncClient(base_url="https://gpu.test", transport=httpx.MockTransport(down))
    gpu = GpuClient("https://gpu.test", KEY, http=http, backoff_s=0, retries=1)
    with pytest.raises(GpuUnavailable, match="Is the pod running"):
        await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)


async def test_a_wrong_key_is_not_retried() -> None:
    host = FakeHost()
    http = httpx.AsyncClient(
        base_url="https://gpu.test", transport=httpx.MockTransport(host.handler)
    )
    gpu = GpuClient("https://gpu.test", "wrong" * 8, http=http, backoff_s=0)
    with pytest.raises(GpuJobFailed, match="rejected the API key"):
        await gpu.status()
    assert len(host.log) == 1


async def test_in_flight_jobs_are_limited() -> None:
    host = FakeHost()
    host.polls_before_done = 3
    gpu = client(host, poll_s=0.01, max_in_flight=2)
    peak = 0
    original = gpu._wait

    async def counting(job_id: str) -> dict[str, Any]:
        nonlocal peak
        live = sum(1 for j in host.jobs.values() if j["status"] == "queued")
        peak = max(peak, live)
        return await original(job_id)

    gpu._wait = counting  # type: ignore[method-assign]
    gen = AceStepMusicGenerator(gpu, dit_model="m")
    reqs = [MusicRequest(["x"], None, 30, 120, "C", seed=s) for s in range(6)]
    await asyncio.gather(*(gen.generate(r) for r in reqs))
    assert peak <= 2


async def test_separation_and_transcription() -> None:
    host = FakeHost()
    host.outputs = {
        f"{s}.flac": b"fLaC" + s.encode() * 100 for s in ("vocals", "drums", "bass", "other")
    }
    stems = await GpuStemSeparator(client(host)).separate(b"RIFF....WAVE" + b"\0" * 100)
    assert set(stems) == {"vocals", "drums", "bass", "other"}
    host.outputs = {
        "transcript.json": json.dumps({"text": "hold on tonight", "language": "en"}).encode()
    }
    t = await GpuTranscriber(client(host)).transcribe(b"RIFF....WAVE" + b"\0" * 100)
    assert (t.text, t.language) == ("hold on tonight", "en")


# --- The host copy is deleted only after the PC's copy is on disk and verified from disk ------


def deletes(host: FakeHost) -> list[str]:
    return [e for e in host.log if e.startswith("DELETE /v1/jobs/")]


def downloads(host: FakeHost) -> list[str]:
    return [e for e in host.log if "/outputs/" in e]


async def test_the_file_lands_on_disk_before_the_host_deletes_it() -> None:
    host = FakeHost()
    gpu = client(host)
    order: list[str] = []
    original = gpu._write_verified

    def spy(job_id: str, out: dict[str, Any], data: bytes) -> Path | None:
        path = original(job_id, out, data)
        order.append(f"landed {path.name if path else None}; deletes so far: {len(deletes(host))}")
        return path

    gpu._write_verified = spy  # type: ignore[method-assign]
    audio = await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)
    assert order == ["landed take.flac; deletes so far: 0"]
    assert len(deletes(host)) == 1 and not host.jobs
    [landed] = list(gpu.spool_dir.rglob("take.flac"))
    assert landed.read_bytes() == audio.data == host.outputs["take.flac"]
    assert not list(gpu.spool_dir.rglob("*.part"))  # no temp file left behind


async def test_a_failed_disk_write_never_deletes_the_host_copy(tmp_path: Path) -> None:
    host = FakeHost()
    blocker = tmp_path / "spool"
    blocker.write_text("a file where the spool folder should be")  # mkdir will fail
    gpu = client(host, spool_dir=blocker)
    with pytest.raises(SpoolWriteError, match="the GPU host keeps its copy"):
        await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)
    assert deletes(host) == [] and len(host.jobs) == 1


async def test_an_interrupted_write_never_deletes_the_host_copy() -> None:
    host = FakeHost()
    gpu = client(host)

    def crash(path: Path) -> bytes:
        raise OSError("disk went away mid-write")

    gpu._read_back = crash  # type: ignore[method-assign]
    with pytest.raises(SpoolWriteError):
        await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)
    assert deletes(host) == [] and len(host.jobs) == 1
    assert not list(gpu.spool_dir.rglob("*.part")) and not list(gpu.spool_dir.rglob("take.flac"))


async def test_a_cancelled_landing_never_deletes_the_host_copy() -> None:
    host = FakeHost()
    gpu = client(host)
    original = gpu._land
    started = asyncio.Event()

    async def slow_land(job_id: str, out: dict[str, Any]) -> Path:
        started.set()
        await asyncio.sleep(10)
        return await original(job_id, out)

    gpu._land = slow_land  # type: ignore[method-assign]
    task = asyncio.create_task(AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert deletes(host) == []


async def test_a_mismatch_on_disk_downloads_again_from_the_host() -> None:
    host = FakeHost()
    gpu = client(host)
    reads = 0

    def flaky_disk(path: Path) -> bytes:
        nonlocal reads
        reads += 1
        data = path.read_bytes()
        return b"bit rot" + data[7:] if reads == 1 else data  # the first read-back is wrong

    gpu._read_back = flaky_disk  # type: ignore[method-assign]
    one_download = len(range(0, len(host.outputs["take.flac"]), 16_384))
    audio = await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)
    assert audio.data == host.outputs["take.flac"]
    assert len(downloads(host)) == 2 * one_download  # downloaded again: the host still had it
    assert len(deletes(host)) == 1  # deleted once, after the verified second landing
    assert not list(gpu.spool_dir.rglob("*.part"))


async def test_a_persistent_mismatch_fails_and_keeps_the_host_copy() -> None:
    host = FakeHost()
    gpu = client(host, download_attempts=2)
    gpu._read_back = lambda path: b"always wrong"  # type: ignore[method-assign]
    with pytest.raises(GpuJobFailed, match="after 2 attempts; the GPU host keeps its copy"):
        await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)
    assert deletes(host) == [] and len(host.jobs) == 1
    assert not list(gpu.spool_dir.rglob("take.flac"))


async def test_a_corrupted_download_is_downloaded_again() -> None:
    host = FakeHost()
    host.corrupt = True
    original = host.handler
    served = 0

    def heal_after_one(request: httpx.Request) -> httpx.Response:
        nonlocal served
        if "/outputs/" in request.url.path:
            served += 1
            if served > len(range(0, len(host.outputs["take.flac"]), 16_384)):
                host.corrupt = False
        return original(request)

    http = httpx.AsyncClient(
        base_url="https://gpu.test", transport=httpx.MockTransport(heal_after_one)
    )
    gpu = GpuClient(
        "https://gpu.test",
        KEY,
        http=http,
        poll_s=0,
        chunk_bytes=16_384,
        spool_dir=Path(tempfile.mkdtemp()),
    )
    audio = await AceStepMusicGenerator(gpu, dit_model="m").generate(REQUEST)
    assert audio.data == host.outputs["take.flac"] and len(deletes(host)) == 1


async def test_health_and_smoke_commands() -> None:
    from pydantic import SecretStr

    from omu.config import Settings
    from omu.services import gpu_control

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_secret_key="x" * 40,
        ace_step_base_url="https://gpu.test",
        ace_step_api_key=SecretStr(KEY),
    )
    host = FakeHost()
    gpu = client(host)

    async def fake_status() -> dict[str, Any]:
        return {
            "backend": "acestep",
            "healthy": True,
            "cuda_check": {
                "ok": True,
                "device": "RTX 4090",
                "vram_gb": 24.0,
                "capability": "8.9",
                "matmul_ms": 9.1,
                "max_abs_error": 0.001,
            },
            "models": {"dit": "acestep-v15-xl-turbo"},
            "queue": {"queued": 0, "running": 0},
            "temp_bytes": 0,
            "idle_stop_in_s": 900,
        }

    gpu.status = fake_status  # type: ignore[method-assign]
    out = await gpu_control.health(settings, gpu)
    assert out.code == 0 and "CUDA self-check: passed on RTX 4090" in out.lines[1]
    text = "\n".join(out.lines)
    # Two idle clocks, each named (S2 2026-12-17, D-170): "idle stop in 1794 s" was the pod's.
    assert "Pod's own idle stop (backstop, on the pod): in 15 min 0 s" in text
    assert "Guard idle stop (server): not known here" in text
    assert "idle stop in 900 s" not in text
    out = await gpu_control.smoke(settings, gpu)
    assert out.code == 0 and "Test take ready:" in out.lines[0] and len(deletes(host)) == 1
    missing = Settings(_env_file=None, app_secret_key="x" * 40)  # type: ignore[call-arg]
    assert (await gpu_control.health(missing)).lines == [
        "Not set (or too short) in .env: ACE_STEP_BASE_URL, ACE_STEP_API_KEY."
    ]


async def _params(gen: AceStepMusicGenerator, request: MusicRequest = REQUEST) -> dict[str, Any]:
    seen: list[dict[str, Any]] = []
    host = FakeHost()
    original = host.handler

    def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/jobs" and request.method == "POST":
            seen.append(json.loads(request.content))
        return original(request)

    http = httpx.AsyncClient(base_url="https://gpu.test", transport=httpx.MockTransport(spy))
    gen.client = GpuClient(
        "https://gpu.test", KEY, http=http, poll_s=0, spool_dir=Path(tempfile.mkdtemp())
    )
    await gen.generate(request)
    params: dict[str, Any] = seen[0]["params"]
    return params


def _gen(**kw: Any) -> AceStepMusicGenerator:
    return AceStepMusicGenerator(client(FakeHost()), dit_model="m", **kw)


async def test_by_default_nothing_new_is_sent() -> None:
    """D-142's settings are off by default: ACE-Step keeps its own CoT behaviour."""
    params = await _params(_gen())
    for name in ("time_signature", "use_cot_caption", "use_cot_language"):
        assert name not in params


async def test_the_caption_never_carries_tempo_or_key_words() -> None:
    from dataclasses import replace

    params = await _params(_gen(), replace(REQUEST, style_tags=["trap", "140 bpm", "in A minor"]))
    assert params["caption"] == "trap"
    assert (params["bpm"], params["key"]) == (96, "A minor")  # those travel as fields


async def test_the_time_signature_is_sent_only_when_asked() -> None:
    from dataclasses import replace

    params = await _params(_gen(send_time_signature=True), replace(REQUEST, time_signature="3/4"))
    assert params["time_signature"] == "3"
    params = await _params(_gen(send_time_signature=True))
    assert params["time_signature"] == "4"  # no time signature in the plan: 4/4


@pytest.mark.parametrize("value", [True, False])
async def test_the_cot_switches_are_sent_when_set(value: bool) -> None:
    params = await _params(_gen(cot_caption=value, cot_language=value))
    assert (params["use_cot_caption"], params["use_cot_language"]) == (value, value)


async def test_the_arabic_normaliser_changes_only_what_ace_step_receives() -> None:
    from dataclasses import replace

    vocalised = [{"name": "Verse 1", "kind": "verse", "lyrics": "كُنْتِي فْبَالِي"}]
    request = replace(REQUEST, structure=vocalised)
    assert (await _params(_gen(), request))["lyrics"] == "[Verse]\nكُنْتِي فْبَالِي"
    params = await _params(_gen(strip_arabic_diacritics=True), request)
    assert params["lyrics"] == "[Verse]\nكنتي فبالي"
    assert request.structure[0]["lyrics"] == "كُنْتِي فْبَالِي"  # the plan itself is untouched


async def test_the_model_check_shows_what_ace_step_loaded_and_used() -> None:
    """D-146: `gpu.py health` prints ACE-Step's own loaded model next to the label OMU asked for,
    and `gpu.py smoke` prints the model ACE-Step reports for its take (acestep.json)."""
    from pydantic import SecretStr

    from omu.config import Settings
    from omu.services import gpu_control

    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_secret_key="x" * 40,
        ace_step_base_url="https://gpu.test",
        ace_step_api_key=SecretStr(KEY),
    )
    host = FakeHost()
    report = {"dit_model": "acestep-v15-turbo", "lm_model": "acestep-5Hz-lm-1.7B"}
    host.outputs = {
        "take.flac": host.outputs["take.flac"],
        "acestep.json": json.dumps(report).encode(),
    }
    gpu = client(host)

    async def status() -> dict[str, Any]:
        return {
            "backend": "acestep",
            "healthy": True,
            "cuda_check": {"ok": False, "error": "n/a"},
            "models": {"dit": "acestep-v15-xl-turbo"},
            "acestep": {
                "loaded_model": "acestep-v15-turbo",
                "loaded_lm_model": "acestep-5Hz-lm-1.7B",
            },
            "queue": {"queued": 0, "running": 0},
        }

    gpu.status = status  # type: ignore[method-assign]
    text = "\n".join((await gpu_control.health(settings, gpu)).lines)
    assert "ACE-Step has loaded: acestep-v15-turbo (LM acestep-5Hz-lm-1.7B)" in text
    assert "asked for acestep-v15-xl-turbo" in text and "NOT the model asked for" in text
    smoke = await gpu_control.smoke(settings, gpu)
    assert smoke.code == 0
    assert any("ACE-Step used: acestep-v15-turbo" in line for line in smoke.lines)
