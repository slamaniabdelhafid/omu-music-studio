"""Voice profiles for conversion end to end on mock providers (D-162): register, list for the
Create switch, and a song sung in the owner's voice, with its record and disclosure."""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from omu.db.models import Asset, StageOutput, VoiceProfile, Workspace
from omu.db.models.enums import AssetKind, Stage, VoiceProfileStatus
from omu.db.session import get_sessionmaker
from omu.pipeline.schemas import VOICE_DISCLOSURE
from omu.providers.audio_utils import synth_wav
from omu.providers.registry import Providers
from omu.providers.voice import MockVoiceConverter
from omu.services import voices

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]


def model_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("model.pth", b"w")
        z.writestr("model.index", b"i")
    return buf.getvalue()


async def my_workspace(client: AsyncClient, auth: Auth) -> uuid.UUID:
    r = await client.get("/v1/me", headers=auth("user_u"))
    assert r.status_code == 200, r.text
    return uuid.UUID(r.json()["workspace_id"])


async def register(providers: Providers, workspace_id: uuid.UUID, **kw: Any) -> uuid.UUID:
    async with get_sessionmaker()() as s, s.begin():
        profile = await voices.register(
            s, providers, workspace_id, name=kw.pop("name", "My voice"), **kw
        )
        return profile.id


async def test_listing_says_whether_conversion_is_on_and_which_profiles_are_ready(
    client: AsyncClient, auth: Auth, providers: Providers
) -> None:
    r = await client.get("/v1/voices", headers=auth("user_u"))
    assert r.status_code == 200, r.text
    assert r.json() == {"conversion": False, "disclosure": VOICE_DISCLOSURE, "profiles": []}

    ws = await my_workspace(client, auth)
    pid = await register(providers, ws, converter="applio", model=model_zip())
    listed = (await client.get("/v1/voices", headers=auth("user_u"))).json()["profiles"]
    assert listed == [
        {"id": str(pid), "name": "My voice", "status": "ready", "converter": "applio"}
    ]
    async with get_sessionmaker()() as s:
        profile = await s.get(VoiceProfile, pid)
        assert profile is not None and profile.model_asset_id is not None
        model = await s.get(Asset, profile.model_asset_id)
        assert model is not None and model.kind is AssetKind.VOICE_MODEL


async def test_profiles_stay_in_their_workspace(
    client: AsyncClient, auth: Auth, providers: Providers
) -> None:
    async with get_sessionmaker()() as s, s.begin():
        other = Workspace(name="someone else")
        s.add(other)
        await s.flush()
        other_id = other.id
    await register(providers, other_id, converter="applio", model=model_zip())
    r = await client.get("/v1/voices", headers=auth("user_u"))
    assert r.json()["profiles"] == []


class Converter(MockVoiceConverter):
    """Reports like a real converter (the mock's "mock" flag makes the song a test run)."""

    async def convert(self, vocal: bytes, **kw: Any) -> Any:
        out = await super().convert(vocal, **kw)
        return type(out)(out.audio, {k: v for k, v in out.report.items() if k != "mock"})


async def test_a_song_in_the_owners_voice_keeps_its_record(
    client: AsyncClient, auth: Auth, providers: Providers, run_job: Any
) -> None:
    providers.voice = Converter()
    ws = await my_workspace(client, auth)
    pid = await register(
        providers, ws, converter="seedvc", target=synth_wav(3, 6.0), settings={"pitch": -2}
    )
    body = {"input": {"prompt": "a song", "voice_profile_id": str(pid)}}
    r = await client.post("/v1/songs", json=body, headers=auth("user_u"))
    assert r.status_code in (200, 201, 202), r.text
    gid = uuid.UUID(r.json()["generation"]["id"])
    assert (await run_job(gid)).value == "succeeded"
    async with get_sessionmaker()() as s:
        mixing = await s.scalar(
            select(StageOutput).where(
                StageOutput.generation_id == gid, StageOutput.stage == Stage.MIXING
            )
        )
        assert mixing is not None
        voice = mixing.output["voice"]
        assert voice["converter"] == "seedvc" and voice["settings"] == {"pitch": -2}
        assert voice["disclosure"] == VOICE_DISCLOSURE
        stems = (
            await s.scalars(select(Asset.stem_name).where(Asset.kind == AssetKind.VOICE_STEM))
        ).all()
        assert sorted(stems) == ["converted_vocal", "instrumental", "lead_vocal"]

    sid = r.json()["song_id"]
    song = (await client.get(f"/v1/songs/{sid}", headers=auth("user_u"))).json()
    vid = song["versions"][-1]["id"]
    detail = (await client.get(f"/v1/songs/{sid}/versions/{vid}", headers=auth("user_u"))).json()
    assert detail["voice"] == {
        "converter": "seedvc", "separator": "mock", "disclosure": VOICE_DISCLOSURE,
    }  # fmt: skip


async def test_a_profile_that_isnt_ready_fails_the_song_instead_of_the_ai_voice(
    client: AsyncClient, auth: Auth, providers: Providers, run_job: Any
) -> None:
    """Never a quiet fallback: the song asked for the owner's voice."""
    providers.voice = MockVoiceConverter()
    ws = await my_workspace(client, auth)
    pid = await register(providers, ws, converter="applio", model=model_zip())
    async with get_sessionmaker()() as s, s.begin():
        profile = await s.get(VoiceProfile, pid)
        assert profile is not None
        profile.status = VoiceProfileStatus.FAILED
    body = {"input": {"prompt": "a song", "voice_profile_id": str(pid)}}
    r = await client.post("/v1/songs", json=body, headers=auth("user_u"))
    if r.status_code >= 400:  # refused up front is fine too
        return
    gid = uuid.UUID(r.json()["generation"]["id"])
    assert (await run_job(gid)).value == "failed"
    async with get_sessionmaker()() as s:
        assert not (await s.scalars(select(Asset).where(Asset.kind == AssetKind.VOICE_STEM))).all()


async def test_a_profiles_voice_clip_cant_be_deleted_from_the_library(
    client: AsyncClient, auth: Auth, providers: Providers
) -> None:
    ws = await my_workspace(client, auth)
    pid = await register(providers, ws, converter="seedvc", target=synth_wav(3, 6.0))
    async with get_sessionmaker()() as s:
        profile = await s.get(VoiceProfile, pid)
        assert profile is not None and profile.target_asset_id is not None
        clip = profile.target_asset_id
    r = await client.delete(f"/v1/uploads/{clip}", headers=auth("user_u"))
    assert r.status_code == 409 and "My voice" in r.json()["detail"]
