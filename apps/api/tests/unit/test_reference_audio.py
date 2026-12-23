"""Reference audio into ACE-Step (D-145), off by default: a representative excerpt of at most 30 s,
cut on the server from the stored analysis, sent to the pod as the `reference` input."""

from __future__ import annotations

import io
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import soundfile as sf

from omu.db.models.enums import AssetKind
from omu.pipeline.graph import run_pipeline
from omu.pipeline.state import PipelineContext
from omu.providers.gpu import AceStepMusicGenerator, GpuClient
from omu.providers.reference_excerpt import MAX_EXCERPT_S, choose_window, reference_excerpt
from tests.unit.test_gpu_client import KEY, REQUEST, FakeHost, client
from tests.unit.test_pipeline import INPUT, make_ctx, store_of


def _wav(seconds: float, rate: int = 44_100) -> bytes:
    t = np.arange(int(rate * seconds)) / rate
    x = 0.2 * np.sin(2 * np.pi * 220 * t)
    buf = io.BytesIO()
    sf.write(buf, np.stack([x, x], 1), rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def test_the_longest_measured_part_is_chosen_and_capped_at_30_s() -> None:
    sections = ["part 1 (0:00-0:20)", "part 2 (0:20-1:30)", "part 3 (1:30-2:00)"]
    assert choose_window(sections, duration_s=120) == (20.0, 50.0)


def test_a_short_part_is_taken_whole() -> None:
    assert choose_window(["part 1 (0:00-0:12)", "part 2 (0:12-0:20)"], duration_s=20) == (0.0, 12.0)


def test_without_timed_sections_the_middle_is_used() -> None:
    assert choose_window(["intro", "verse"], duration_s=100) == (35.0, 65.0)
    assert choose_window([], duration_s=18) == (0.0, 18.0)


def test_the_excerpt_is_cut_on_the_server_as_flac() -> None:
    data = reference_excerpt(_wav(90), ["part 1 (0:00-0:40)", "part 2 (0:40-1:30)"])
    audio, rate = sf.read(io.BytesIO(data))
    assert sf.info(io.BytesIO(data)).format == "FLAC"
    assert abs(len(audio) / rate - MAX_EXCERPT_S) < 0.01
    assert MAX_EXCERPT_S == 30.0


async def test_off_by_default_no_reference_reaches_the_music_model() -> None:
    ctx = make_ctx()
    ref = store_of(ctx).add_upload(AssetKind.REFERENCE_UPLOAD, _wav(40))
    await run_pipeline(ctx, INPUT.model_copy(update={"reference_asset_ids": [ref]}))
    assert all(r.reference_audio is None for r in ctx.providers.music.requests)  # type: ignore[attr-defined]


async def test_switched_on_every_take_gets_the_same_excerpt() -> None:
    ctx = make_ctx()
    ref = store_of(ctx).add_upload(AssetKind.REFERENCE_UPLOAD, _wav(40))
    ctx = PipelineContext(ctx.providers, ctx.store, 3, use_reference_audio=True)
    await run_pipeline(ctx, INPUT.model_copy(update={"reference_asset_ids": [ref]}))
    sent = [r.reference_audio for r in ctx.providers.music.requests]  # type: ignore[attr-defined]
    assert len(sent) == 3 and sent[0] and len(set(sent)) == 1


async def test_switched_on_without_a_reference_nothing_is_sent() -> None:
    ctx = make_ctx()
    ctx = PipelineContext(ctx.providers, ctx.store, 3, use_reference_audio=True)
    await run_pipeline(ctx, INPUT)
    assert all(r.reference_audio is None for r in ctx.providers.music.requests)  # type: ignore[attr-defined]


async def _job(request: Any, host: FakeHost | None = None) -> dict[str, Any]:
    host = host or FakeHost()
    seen: list[dict[str, Any]] = []
    original = host.handler

    def spy(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/v1/jobs" and r.method == "POST":
            seen.append(json.loads(r.content))
        return original(r)

    http = httpx.AsyncClient(base_url="https://gpu.test", transport=httpx.MockTransport(spy))
    gen = AceStepMusicGenerator(
        GpuClient("https://gpu.test", KEY, http=http, poll_s=0, spool_dir=Path(tempfile.mkdtemp())),
        dit_model="acestep-v15-xl-turbo",
    )
    audio = await gen.generate(request)
    return {"job": seen[0], "meta": audio.meta, "host": host}


async def test_the_reference_travels_as_the_pods_reference_input() -> None:
    plain = await _job(REQUEST)
    assert plain["job"]["inputs"] == {}
    with_ref = await _job(replace(REQUEST, reference_audio=b"fLaC" + b"\x02" * 100))
    assert set(with_ref["job"]["inputs"]) == {"reference"}
    # A different reference is a different job, never a cached one.
    assert with_ref["job"]["idempotency_key"] != plain["job"]["idempotency_key"]


async def test_the_model_name_is_sent_not_only_recorded() -> None:
    job = (await _job(REQUEST))["job"]
    assert job["params"]["dit_model"] == "acestep-v15-xl-turbo"


async def test_ace_steps_own_report_of_the_take_is_kept() -> None:
    host = FakeHost()
    report = {"dit_model": "acestep-v15-turbo", "lm_model": "acestep-5Hz-lm-1.7B", "prompt": "x"}
    host.outputs = {
        "take.flac": host.outputs["take.flac"],
        "acestep.json": json.dumps(report).encode(),
    }
    result = await _job(REQUEST, host)
    assert result["meta"]["dit_model"] == "acestep-v15-xl-turbo"  # what OMU asked for
    assert result["meta"]["acestep"]["dit_model"] == "acestep-v15-turbo"  # what ACE-Step used
    assert result["meta"]["acestep"]["lm_model"] == "acestep-5Hz-lm-1.7B"


async def test_an_older_pod_without_the_report_still_works() -> None:
    result = await _job(REQUEST)
    assert "acestep" not in result["meta"]


@pytest.mark.parametrize("seconds", [5.0, 29.0])
def test_a_short_reference_is_sent_whole(seconds: float) -> None:
    data = reference_excerpt(_wav(seconds), [])
    audio, rate = sf.read(io.BytesIO(data))
    assert abs(len(audio) / rate - seconds) < 0.01


def test_the_owner_can_see_it_is_off_by_default() -> None:
    from tests.unit.test_config import make

    assert make().acestep_use_reference_audio is False
    text = (Path(__file__).resolve().parents[4] / ".env.example").read_text(encoding="utf-8")
    assert "ACESTEP_USE_REFERENCE_AUDIO=false" in text


def test_client_helper_is_shared() -> None:
    assert isinstance(client(FakeHost()), GpuClient)
