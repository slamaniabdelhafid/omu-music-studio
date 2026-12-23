"""OMU Studio end to end on mock providers (D-118): open a generated song (stems as tracks, mock
stems labelled), save with revisions, upload a recording, export a real render, the separation
rule, and tenancy."""

from __future__ import annotations

import io
import uuid
from collections.abc import Callable
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from httpx import AsyncClient

from omu.config import Settings
from omu.db.session import get_sessionmaker
from omu.providers.registry import Providers
from omu.studio.jobs import run_job as run_studio_job
from tests.integration.conftest import MODES, RecordingQueue, isolated_settings
from tests.integration.test_ideas import song

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]


@pytest.fixture
def app_settings(mode: str) -> Settings:
    """These tests edit stem tracks, so they turn on the development flag that shows the mock
    separator's stems (D-129); tests/integration/test_studio_stems.py covers the default."""
    return isolated_settings(**MODES[mode], studio_mock_stem_tracks=True)


def wav(seconds: float = 2.0, level: float = 0.3, rate: int = 48_000) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    x = (np.sin(2 * np.pi * 220 * t) * level).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, x, rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


async def open_studio(client: AsyncClient, auth: Auth, sid: str, who: str = "user_u") -> Any:
    r = await client.post(f"/v1/songs/{sid}/studio", headers=auth(who))
    assert r.status_code == 200, r.text
    return r.json()


async def run_tasks(queue: RecordingQueue, providers: Providers) -> list[str]:
    out = []
    for name, item in queue.tasks:
        assert name == "studio_job"
        async with get_sessionmaker()() as s:
            out.append(await run_studio_job(s, providers, item))
    queue.tasks.clear()
    return out


async def test_opening_a_song_shows_its_stems_and_mix_as_tracks(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    names = [t["name"] for t in p["data"]["tracks"]]
    assert names == ["AI Vocals", "Drums", "Bass", "Other instruments", "Original mix", "My Vocals"]
    # The mock separator makes copies of the mix, never real stems: said plainly.
    assert p["stems"] == "mock" and "MOCK" in p["data"]["tracks"][0]["source_note"]
    assert p["data"]["tracks"][4]["mute"] is True  # the original, muted for comparison
    assert p["separation_available"] is False
    for t in p["data"]["tracks"][:5]:
        [clip] = t["clips"]
        asset = p["assets"][clip["asset_id"]]
        assert asset["url"] and clip["duration"] > 0
    # Opening again loads the same project, not a new one.
    again = await open_studio(client, auth, sid)
    assert again["id"] == p["id"] and again["revision"] == 1


async def test_save_and_reopen_keeps_the_edits_and_refuses_a_stale_save(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    data = p["data"]
    data["tracks"][0]["mute"] = True
    data["tracks"][1]["clips"][0]["start"] = 1.5
    data["tracks"][1]["name"] = "Beat"
    r = await client.put(
        f"/v1/studio/{p['id']}", json={"revision": 1, "data": data}, headers=auth("user_u")
    )
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 2
    reopened = await open_studio(client, auth, sid)
    assert reopened["data"]["tracks"][0]["mute"] is True
    assert reopened["data"]["tracks"][1]["clips"][0]["start"] == 1.5
    assert reopened["data"]["tracks"][1]["name"] == "Beat"
    stale = await client.put(
        f"/v1/studio/{p['id']}", json={"revision": 1, "data": data}, headers=auth("user_u")
    )
    assert stale.status_code == 409


async def test_a_save_cannot_point_at_audio_that_is_not_yours(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    data = p["data"]
    data["tracks"][0]["clips"][0]["asset_id"] = str(uuid.uuid4())
    r = await client.put(
        f"/v1/studio/{p['id']}", json={"revision": 1, "data": data}, headers=auth("user_u")
    )
    assert r.status_code == 422 and "not in your library" in r.text


async def test_a_recording_is_stored_and_rendered_into_the_export(
    client: AsyncClient, auth: Auth, run_job: Any, queue: RecordingQueue, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    r = await client.put(
        f"/v1/studio/{p['id']}/recordings?take=1",
        content=wav(),
        headers={**auth("user_u"), "Content-Type": "audio/wav"},
    )
    assert r.status_code == 201, r.text
    take = r.json()
    assert take["kind"] == "voice_take" and take["duration_s"] == pytest.approx(2.0, abs=0.01)
    data = p["data"]
    vocal = data["tracks"][-1]
    vocal["clips"] = [
        {"id": "rec1", "asset_id": take["id"], "name": "Take 1", "start": 0.5, "duration": 2.0}
    ]
    for t in data["tracks"][:-1]:
        t["mute"] = True  # only the recording plays
    r = await client.put(
        f"/v1/studio/{p['id']}", json={"revision": 1, "data": data}, headers=auth("user_u")
    )
    assert r.status_code == 200, r.text

    r = await client.post(
        f"/v1/studio/{p['id']}/jobs",
        json={"kind": "export", "params": {"format": "wav", "stems": True}},
        headers=auth("user_u"),
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]
    assert await run_tasks(queue, providers) == ["done"]
    job = (await client.get(f"/v1/studio/jobs/{job_id}", headers=auth("user_u"))).json()
    assert job["status"] == "done"
    mix = job["assets"][job["result"]["mix_asset_id"]]
    audio = await client.get(mix["url"].replace("http://test", ""))
    x, rate = sf.read(io.BytesIO(audio.content), always_2d=True)
    assert rate == 44_100 and x.shape[0] == pytest.approx(2.5 * rate, abs=2)
    assert np.max(np.abs(x[: int(0.4 * rate)])) < 1e-4  # silence before the take starts
    assert np.max(np.abs(x[int(1.0 * rate) :])) > 0.2  # the take, at its level
    assert set(job["result"]["tracks"]) == {t["id"] for t in data["tracks"] if t["clips"]}


async def test_separation_is_refused_without_a_real_separator(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    r = await client.post(
        f"/v1/studio/{p['id']}/jobs", json={"kind": "separate"}, headers=auth("user_u")
    )
    assert r.status_code == 409 and "GPU" in r.text


async def test_another_workspace_sees_nothing(
    client: AsyncClient, auth: Auth, run_job: Any, mode: str
) -> None:
    if mode != "saas":
        pytest.skip("one workspace in personal mode")
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    assert (await client.get(f"/v1/studio/{p['id']}", headers=auth("user_v"))).status_code == 404
    r = await client.post(f"/v1/songs/{sid}/studio", headers=auth("user_v"))
    assert r.status_code == 404


@pytest.mark.parametrize("operation", ["clean", "enhance", "ai_mix", "ai_master"])
async def test_processing_a_take_makes_a_new_version_and_keeps_the_original(
    client: AsyncClient,
    auth: Auth,
    run_job: Any,
    queue: RecordingQueue,
    providers: Providers,
    operation: str,
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    original = wav(3.0, level=0.2)
    r = await client.put(
        f"/v1/studio/{p['id']}/recordings?take=1",
        content=original,
        headers={**auth("user_u"), "Content-Type": "audio/wav"},
    )
    take = r.json()
    data = p["data"]
    data["tracks"][-1]["clips"] = [
        {"id": "rec1", "asset_id": take["id"], "name": "Take 1", "start": 1.0, "duration": 3.0}
    ]
    r = await client.put(
        f"/v1/studio/{p['id']}", json={"revision": 1, "data": data}, headers=auth("user_u")
    )
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/v1/studio/{p['id']}/jobs",
        json={"kind": "process", "params": {"clip_id": "rec1", "operation": operation}},
        headers=auth("user_u"),
    )
    assert r.status_code == 202, r.text
    assert await run_tasks(queue, providers) == ["done"]
    job = (await client.get(f"/v1/studio/jobs/{r.json()['id']}", headers=auth("user_u"))).json()
    assert job["status"] == "done", job["error"]
    result = job["result"]
    processed = job["assets"][result["asset_id"]]
    assert processed["kind"] == "studio_processed"
    # Mock LLM: the label must say DSP, never claim AI.
    assert "AI" not in result["label"] or "AI-assisted" not in result["label"]
    assert "DSP" in result["label"]
    assert "doesn't correct pitch or timing" in result["summary"]
    audio = await client.get(processed["url"].replace("http://test", ""))
    x, rate = sf.read(io.BytesIO(audio.content), always_2d=True)
    assert x.shape[0] == pytest.approx(3.0 * rate, abs=2)  # same length: crossfadable
    # The original recording is untouched.
    again = await client.get(take["url"].replace("http://test", ""))
    assert again.content == original
