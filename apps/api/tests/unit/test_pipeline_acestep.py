"""Pipeline behaviour added for ACE-Step prompting (D-142) and lyric accuracy (D-143), on mocks."""

from __future__ import annotations

import pytest

from omu.pipeline.graph import run_pipeline
from omu.pipeline.mock_responses import MOCK_RESPONDERS, blueprint, brief
from omu.pipeline.schemas import Blueprint, CreativeBrief
from omu.pipeline.state import PipelineContext
from omu.providers.llm import MockLLM
from tests.unit.test_pipeline import INPUT, make_ctx


def _with_tags(tags: list[str]) -> MockLLM:
    def tagged(prompt: str) -> Blueprint:
        bp = blueprint(prompt)
        return bp.model_copy(update={"style_tags": tags, "bpm": 106})

    def steady(prompt: str) -> CreativeBrief:  # a tempo range that keeps the plan at 106 bpm
        return brief(prompt).model_copy(update={"tempo_min": 100, "tempo_max": 112})

    return MockLLM({**MOCK_RESPONDERS, Blueprint: tagged, CreativeBrief: steady})


async def test_tempo_and_key_words_are_removed_from_the_style_tags_and_recorded() -> None:
    ctx = make_ctx()
    object.__setattr__(ctx.providers, "llm", _with_tags(["trap", "140 bpm", "in F minor", "dark"]))
    final = await run_pipeline(ctx, INPUT)
    bp = final["blueprint"]
    assert bp.style_tags == ["trap", "dark"]
    notes = " | ".join(bp.adjustments)
    assert "140 bpm" in notes and "in F minor" in notes
    assert "the style tags say 140 bpm" in notes  # the contradiction with the plan's 106 bpm
    # The music model received the clean tags.
    assert ctx.providers.music.requests[0].style_tags == ["trap", "dark"]  # type: ignore[attr-defined]


async def test_the_blueprint_prompt_keeps_tempo_and_key_out_of_the_tags() -> None:
    ctx = make_ctx()
    await run_pipeline(ctx, INPUT)
    from omu.pipeline.nodes import blueprint as node

    assert "never tempo, BPM, key or time signature" in node.SYSTEM


async def test_the_critic_measures_lyric_accuracy_and_stores_it() -> None:
    ctx = make_ctx()
    final = await run_pipeline(ctx, INPUT)
    accuracy = final["critic"].lyric_accuracy
    assert [a.index for a in accuracy] == [0, 1, 2]
    # The mock transcriber hears "[mock transcript] la la la, hold on tonight": nothing matches.
    assert all(a.unit == "word" and a.rate is not None and a.rate >= 0.8 for a in accuracy)
    assert isinstance(ctx.providers.llm, MockLLM)
    critic_prompt = next(p for t, p in ctx.providers.llm.calls if t == "critic")
    assert '"lyric_error_rate"' in critic_prompt


async def test_an_instrumental_gets_no_lyric_measurement() -> None:
    ctx = make_ctx()
    final = await run_pipeline(ctx, INPUT.model_copy(update={"lyrics": None}))
    assert final["critic"].lyric_accuracy == []


@pytest.mark.parametrize(("mark", "below"), [(None, None), (0.0, False), (10.0, True)])
async def test_the_pass_mark_is_recorded_but_changes_nothing(
    mark: float | None, below: bool | None
) -> None:
    ctx = make_ctx()
    ctx = PipelineContext(ctx.providers, ctx.store, 3, critic_pass_mark=mark)
    final = await run_pipeline(ctx, INPUT)
    critic = final["critic"]
    assert critic.pass_mark == mark and critic.best_below_pass_mark is below
    assert final["selection"].selected_index == final["selection"].ranking[0]  # no re-roll
