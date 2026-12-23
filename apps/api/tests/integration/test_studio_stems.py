"""Mock stems in the Studio (D-129): by default a song whose stems come from the mock separator
opens with the Original mix as its one playing track; a project saved with mock stem tracks loses
them on the next open (recordings kept); real stems from a GPU session come back as tracks."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient

from omu.db.models import StudioProject
from omu.db.session import get_sessionmaker
from omu.providers.registry import Providers
from omu.services.studio import reconcile_stems
from omu.studio.model import ProjectDoc
from tests.integration.test_ideas import song
from tests.integration.test_stem_batch import FakeDemucs, run_all, the_plan

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]


async def open_studio(client: AsyncClient, auth: Auth, sid: str) -> Any:
    r = await client.post(f"/v1/songs/{sid}/studio", headers=auth("user_u"))
    assert r.status_code == 200, r.text
    return r.json()


def names(p: Any) -> list[str]:
    return [t["name"] for t in p["data"]["tracks"]]


async def test_mock_stems_are_not_tracks_and_the_original_mix_plays(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    assert names(p) == ["Original mix", "My Vocals"]
    mix = p["data"]["tracks"][0]
    assert mix["mute"] is False and len(mix["clips"]) == 1
    assert p["stems"] == "mock" and "GPU session" in p["stems_note"]
    assert p["data"]["meta"]["mock_stems_hidden"] is True
    again = await open_studio(client, auth, sid)
    assert again["revision"] == 1 and names(again) == names(p)


async def test_a_saved_project_with_mock_stem_tracks_loses_them_on_open(
    client: AsyncClient, auth: Auth, run_job: Any
) -> None:
    sid = await song(client, auth, run_job)
    p = await open_studio(client, auth, sid)
    # Rebuild the project as the Studio made it before D-129: four mock stem tracks, the mix muted,
    # plus a recording the owner made, which must survive.
    stems = {a["stem_name"]: a for a in p["assets"].values() if a["kind"] == "stem"}
    assert len(stems) == 4
    data = p["data"]
    mix = data["tracks"][0]
    old_tracks = [
        {
            "id": uuid.uuid4().hex[:12],
            "name": n,
            "kind": "instrumental",
            "clips": [{**mix["clips"][0], "id": uuid.uuid4().hex[:12], "asset_id": a["id"]}],
        }
        for n, a in stems.items()
    ]
    data["tracks"] = [*old_tracks, {**mix, "mute": True}, data["tracks"][1]]
    data["meta"] = {"origin": "song", "stems": "mock"}
    async with get_sessionmaker()() as s:
        row = await s.get(StudioProject, uuid.UUID(p["id"]))
        assert row is not None
        row.data = data
        await s.commit()

    after = await open_studio(client, auth, sid)
    assert names(after) == ["Original mix", "My Vocals"]
    assert after["data"]["tracks"][0]["mute"] is False
    assert after["revision"] == p["revision"] + 1
    assert after["data"]["meta"]["mock_stems_hidden"] is True


async def test_real_stems_from_a_gpu_session_come_back_as_tracks(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    sid = await song(client, auth, run_job)
    before = await open_studio(client, auth, sid)
    assert names(before) == ["Original mix", "My Vocals"]
    [c] = [c for c in (await the_plan()).todo if str(c.song_id) == sid]
    providers.separator = FakeDemucs()
    out = await run_all(providers, [c])
    assert out.failed is None
    after = await open_studio(client, auth, sid)
    assert after["stems"] == "real"
    assert names(after) == [
        "AI Vocals",
        "Drums",
        "Bass",
        "Other instruments",
        "Original mix",
        "My Vocals",
    ]
    assert after["data"]["tracks"][4]["mute"] is True  # the original, for comparison
    for t in after["data"]["tracks"][:4]:
        assert after["assets"][t["clips"][0]["asset_id"]]["separator"] == "demucs"
        assert "GPU session" in t["source_note"]
    # Nothing more to reconcile: opening again changes nothing.
    again = await open_studio(client, auth, sid)
    assert again["revision"] == after["revision"]


def test_reconcile_leaves_a_project_alone_when_nothing_is_off() -> None:
    doc = ProjectDoc.model_validate({"title": "x", "tracks": [], "meta": {}})
    assert reconcile_stems(doc, {}) is None


def _asset(i: int, stem: str) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        id=uuid.UUID(int=i), meta={"separator": "mock"}, duration_s=10.0, stem_name=stem
    )


def _clip(asset: int, versions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex[:12],
        "asset_id": str(uuid.UUID(int=asset)),
        "name": "c",
        "start": 0,
        "duration": 10,
        "versions": versions or [],
        "active_version": versions[0]["id"] if versions else None,
    }


def _doc(tracks: list[dict[str, Any]]) -> ProjectDoc:
    return ProjectDoc.model_validate({"title": "x", "tracks": tracks, "meta": {}})


def test_reconcile_keeps_the_owners_tracks_and_needs_the_mix() -> None:
    """Review S2/S3: only untouched separator tracks go, and only when the mix can play."""
    stems = {"vocals": _asset(1, "vocals"), "drums": _asset(2, "drums")}
    processed = [
        {"id": "v1", "asset_id": str(uuid.UUID(int=9)), "operation": "clean", "label": "Clean"}
    ]
    tracks = [
        {"id": "a", "name": "AI Vocals", "kind": "ai_vocal", "clips": [_clip(1, processed)]},
        {"id": "b", "name": "Drums", "kind": "instrumental", "clips": [_clip(2)]},
        {"id": "c", "name": "My Vocals", "kind": "vocal", "clips": [_clip(1)]},
    ]
    # No Original mix: nothing is removed (the stems are the only audio).
    assert reconcile_stems(_doc(tracks), stems) is None  # type: ignore[arg-type]
    mix = {"id": "m", "name": "Original mix", "kind": "mix", "mute": True, "clips": [_clip(5)]}
    out = reconcile_stems(_doc([*tracks, mix]), stems)  # type: ignore[arg-type]
    assert out is not None
    # The processed AI vocal and the owner's own track stay; the untouched Drums go.
    assert [t.name for t in out.tracks] == ["AI Vocals", "My Vocals", "Original mix"]
    assert out.tracks[-1].mute is True  # a stem track is still there, so the mix stays muted


def test_reconcile_adds_every_real_stem_no_clip_plays_yet() -> None:
    """Final review S-3: one stem already in use (a processed track the batch switched) must
    not stop the other real stems from coming back as tracks."""
    from types import SimpleNamespace

    def real(i: int, stem: str) -> Any:
        return SimpleNamespace(
            id=uuid.UUID(int=i), meta={"separator": "demucs"}, duration_s=10.0, stem_name=stem
        )

    stems = {
        "vocals": real(1, "vocals"),
        "drums": real(2, "drums"),
        "bass": real(3, "bass"),
        "other": real(4, "other"),
    }
    doc = ProjectDoc.model_validate(
        {
            "title": "x",
            "meta": {"mock_stems_hidden": True},
            "tracks": [
                {"id": "a", "name": "AI Vocals", "kind": "ai_vocal", "clips": [_clip(1)]},
                {"id": "m", "name": "Original mix", "kind": "mix", "clips": [_clip(9)]},
            ],
        }
    )
    out = reconcile_stems(doc, stems)  # type: ignore[arg-type]
    assert out is not None
    names = [t.name for t in out.tracks]
    assert names.count("AI Vocals") == 1 and {"Drums", "Bass", "Other instruments"} <= set(names)
    assert reconcile_stems(out, stems) is None  # nothing more to add  # type: ignore[arg-type]
