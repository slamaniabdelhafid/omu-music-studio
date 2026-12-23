"""A Brazilian Portuguese phonk song end to end on mock providers (D-126): the language code
reaches the music provider, and a short song with a repeated hook doesn't trip the arranger,
the tags or the Critic."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from omu.db.models import StageOutput
from omu.db.models.enums import Stage
from omu.db.session import get_sessionmaker
from omu.pipeline.schemas import Blueprint
from omu.providers.music import MockMusicGenerator
from omu.providers.registry import Providers

pytestmark = pytest.mark.integration
Auth = Callable[[str], dict[str, str]]

HOOK = "Mar de prata, luz do dia"
LYRICS = "\n".join([HOOK, HOOK, "Batida pesada, a noite inteira", HOOK, HOOK, "Mar de prata (ei!)"])


class Recording(MockMusicGenerator):
    """The mock already keeps every request in `requests`."""

    def __init__(self) -> None:
        super().__init__(max_seconds=0.25)


async def test_a_portuguese_phonk_song_runs_end_to_end_with_its_language(
    client: AsyncClient, auth: Auth, run_job: Any, providers: Providers
) -> None:
    music = Recording()
    providers.music = music
    body = {
        "input": {
            "prompt": "Brazilian phonk, 130 BPM, fully electronic: distorted 808, cowbell, "
            "chopped vocal hook, no live instruments",
            "lyrics": LYRICS,
            "language": "pt",
            "mood": {"valence": -0.2, "energy": 0.9, "texture": 1.0, "tags": ["brazilian phonk"]},
            "target_duration_s": 80,
            "takes": 2,
        }
    }
    r = await client.post("/v1/songs", json=body, headers=auth("user_u"))
    assert r.status_code in (200, 201, 202), r.text
    gen_id = uuid.UUID(r.json()["generation"]["id"])
    result = await run_job(gen_id)
    assert result.value == "succeeded"
    assert len(music.requests) == 2  # the song's own take count (D-126)
    assert {q.language for q in music.requests} == {"pt"}
    async with get_sessionmaker()() as s:
        rows = dict(
            (
                await s.execute(
                    select(StageOutput.stage, StageOutput.output).where(
                        StageOutput.generation_id == gen_id
                    )
                )
            ).all()
        )
    bp = Blueprint.model_validate(rows[Stage.BLUEPRINT])
    assert 70 <= bp.total_duration_s <= 90  # rescaled to the short target
    assert bp.style_tags and rows.get(Stage.CRITIC)  # tags made, the Critic ran
    placed = "\n".join(s.lyrics or "" for s in bp.sections)
    assert placed.count("Mar de prata") >= 4  # the repeated hook survives placement


@pytest.mark.parametrize("bad", ["xx", "portuguese", "pt-BR!"])
async def test_an_unknown_language_is_refused(client: AsyncClient, auth: Auth, bad: str) -> None:
    body = {"input": {"prompt": "x", "language": bad}}
    r = await client.post("/v1/songs", json=body, headers=auth("user_u"))
    assert r.status_code == 422 and "language" in r.text
