"""Reference and sample analysis end to end on generated audio (D-086): upload a song made in
code, run the whole pipeline with the native analyzer (everything else mocked), and check that
the stages measured the tempo and key the audio was made with, and that the plan honours them
(D-052 rule 6). Inspiration only: nothing from the reference is copied into the song."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient

from omu.providers.dsp import NativeAudioAnalyzer
from omu.providers.registry import Providers
from omu.testaudio import Section, SongSpec, render_song, wav_bytes
from tests.integration.test_library import _put, _start

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]

REFERENCE = SongSpec(
    120,
    "C",
    "major",
    [Section("verse", 8, [1, 4, 5, 1], 0.7), Section("chorus", 8, [4, 5, 6, 4], 1.0)],
)
SAMPLE = SongSpec(
    120, "A", "minor", [Section("loop", 8, [1, 6, 4, 5], 1.0)]
)  # same tempo as the reference


async def upload(client: AsyncClient, auth: Auth, kind: str, data: bytes) -> str:
    started = await _start(client, auth, kind=kind, size_bytes=len(data))
    assert await _put(client, started, data) == 204
    r = await client.post(f"/v1/uploads/{started['asset']['id']}/complete", headers=auth("user_u"))
    assert r.status_code == 200, r.text
    return str(r.json()["id"])


async def test_reference_and_sample_are_measured_and_honoured(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    providers.analyzer = NativeAudioAnalyzer()
    ref = await upload(client, auth, "reference_upload", wav_bytes(render_song(REFERENCE)))
    sample = await upload(client, auth, "sample_upload", wav_bytes(render_song(SAMPLE)))
    body = {
        "input": {
            "prompt": "something in this spirit",
            "reference_asset_ids": [ref],
            "sample_asset_id": sample,
            "target_duration_s": 60,
        }
    }
    r = await client.post("/v1/songs", json=body, headers=auth("user_u"))
    assert r.status_code == 202, r.text
    gen_id = r.json()["generation"]["id"]
    assert (await run_job(uuid.UUID(gen_id))).value == "succeeded"
    stages = {
        s["stage"]: s
        for s in (await client.get(f"/v1/generations/{gen_id}", headers=auth("user_u"))).json()[
            "stages"
        ]
    }

    [measured] = stages["reference_analysis"]["output"]["references"]
    assert abs(measured["bpm"] - REFERENCE.bpm) <= 1.0
    assert measured["key"] == REFERENCE.key
    assert len(measured["sections"]) >= 2

    s = stages["sample_analysis"]["output"]
    assert abs(s["bpm"] - SAMPLE.bpm) <= 1.0 and s["key"] == SAMPLE.key

    # The plan follows the reference's tempo and key (rule 6 clamps the mock's plan to them).
    plan = stages["blueprint"]["output"]
    assert abs(plan["bpm"] - REFERENCE.bpm) <= 1 and plan["key"] == REFERENCE.key
