"""Letting the model be freer (D-148 to D-150): Auto mood, Auto length and "Inspire from my songs".
All three are off by default, and then nothing changes."""

from __future__ import annotations

import io
import uuid
from typing import Any

import numpy as np
import pytest
import soundfile as sf
from pydantic import ValidationError

from omu.db.models.enums import AssetKind
from omu.pipeline.captions import FREE_CAPTION_MAX, free_caption, reference_caption, traits_from
from omu.pipeline.graph import run_pipeline
from omu.pipeline.mock_responses import MOCK_RESPONDERS, blueprint
from omu.pipeline.nodes.blueprint import MAX_AUTO_LENGTH_S
from omu.pipeline.schemas import Blueprint, CreativeBrief, GenerationInput, ReferenceAnalysis
from omu.providers.audio import AudioFeatures
from omu.providers.llm import MockLLM
from omu.providers.reference_excerpt import MAX_EXCERPT_S, best_window, reference_excerpt
from tests.unit.test_pipeline import INPUT, make_ctx, store_of

MOOD_WORDS = ("nostalgic", "driving", "warm", "hazy", "uplifting", "bright", "intense")


def _wav(parts: list[tuple[float, float]], rate: int = 22_050) -> bytes:
    """A stereo WAV made of (seconds, amplitude) parts."""
    chunks = []
    for seconds, amp in parts:
        t = np.arange(int(rate * seconds)) / rate
        chunks.append(amp * np.sin(2 * np.pi * 220 * t))
    x = np.concatenate(chunks).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, np.stack([x, x], 1), rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# --- the input --------------------------------------------------------------------------------


def test_everything_is_off_by_default() -> None:
    inp = GenerationInput(prompt="a song")
    assert (inp.auto_mood, inp.auto_length, inp.inspire) == (False, False, False)


def test_a_description_is_still_needed_outside_inspire_mode() -> None:
    with pytest.raises(ValidationError, match="description"):
        GenerationInput(prompt="  ")


def test_inspire_mode_needs_lyrics_and_a_reference_but_no_description() -> None:
    ref = uuid.uuid4()
    ok = GenerationInput(prompt="", lyrics="la la", reference_asset_ids=[ref], inspire=True)
    assert ok.prompt == ""
    with pytest.raises(ValidationError, match="lyrics"):
        GenerationInput(prompt="", reference_asset_ids=[ref], inspire=True)
    with pytest.raises(ValidationError, match="reference"):
        GenerationInput(prompt="", lyrics="la la", inspire=True)
    with pytest.raises(ValidationError, match="inspire_reference_index"):
        GenerationInput(
            prompt="",
            lyrics="la",
            reference_asset_ids=[ref],
            inspire=True,
            inspire_reference_index=1,
        )


# --- the captions -----------------------------------------------------------------------------


def brief(**over: Any) -> CreativeBrief:
    base: dict[str, Any] = {
        "genre": "chaabi-pop",
        "mood_descriptors": ["warm", "nostalgic", "uplifting"],
        "tempo_min": 100,
        "tempo_max": 112,
        "vocal_style": "Male lead, warm tenor, melismatic Arabic dialect phrasing",
        "instrumentation": [
            "mandole (lead melodic hook)",
            "darbuka",
            "oud",
            "qraqeb",
            "strings pad",
        ],
        "production_notes": "light reverb",
    }
    return CreativeBrief(**(base | over))


def test_the_free_caption_is_short_and_has_no_mood_words() -> None:
    tags = free_caption(brief())
    assert tags == ["chaabi-pop", "mandole", "darbuka", "oud", "male vocals"]
    assert len(tags) <= FREE_CAPTION_MAX
    assert not any(w in " ".join(tags) for w in MOOD_WORDS)
    assert free_caption(brief(vocal_style=None))[-1] == "instrumental"
    assert free_caption(brief(vocal_style="Breathy female lead"))[-1] == "female vocals"


def test_traits_come_only_from_measurements() -> None:
    f = AudioFeatures(
        duration_s=180,
        bpm=82,
        key="A minor",
        loudness_lufs=-9,
        spectral_centroid_hz=1200,
        crest_db=8.0,
        band_db={"low": -4.0, "mid": -3.0, "high": -12.0},
        stereo_width=0.4,
    )
    stems = {"vocals": -18.0, "drums": -16.0, "bass": -14.0, "other": -20.0}
    assert traits_from(f, stems) == [
        "slow",
        "dark",
        "dense",
        "bass-heavy",
        "wide stereo",
        "vocals",
        "prominent drums",
    ]
    quiet = traits_from(
        AudioFeatures(duration_s=60, bpm=128, key=None, loudness_lufs=None),
        {
            "vocals": -60.0,
            "drums": -55.0,
            "bass": -30.0,
            "other": -20.0,
        },
    )
    assert quiet == ["upbeat", "instrumental", "sparse percussion"]


def ref(traits: list[str]) -> ReferenceAnalysis:
    return ReferenceAnalysis(asset_id=uuid.uuid4(), bpm=90, key="A minor", traits=traits)


def test_the_reference_caption_leads_with_the_main_reference() -> None:
    refs = [ref(["dark", "slow", "vocals"]), ref(["bright", "slow", "wide stereo"])]
    assert reference_caption(refs, main=1) == ["bright", "slow", "wide stereo", "dark", "vocals"]
    assert reference_caption(refs, main=0)[:3] == ["dark", "slow", "vocals"]
    assert reference_caption([ref([])], main=0) == []


# --- the best 30 seconds ------------------------------------------------------------------------


def test_the_loudest_30_seconds_are_chosen() -> None:
    audio = _wav([(40, 0.05), (35, 0.6), (30, 0.1)])
    start, end = best_window(
        audio, ["part 1 (0:00-0:40)", "part 2 (0:40-1:15)", "part 3 (1:15-1:45)"]
    )
    assert (start, end) == (40.0, 70.0)
    data = reference_excerpt(audio, ["part 1 (0:00-0:40)", "part 2 (0:40-1:15)"])
    piece, rate = sf.read(io.BytesIO(data))
    assert abs(len(piece) / rate - MAX_EXCERPT_S) < 0.01
    assert float(np.sqrt(np.mean(piece**2))) > 0.3  # the loud part, not the quiet intro


def test_without_sections_the_loudest_window_on_a_grid_wins() -> None:
    audio = _wav([(50, 0.05), (30, 0.7), (40, 0.05)])
    start, _end = best_window(audio, [])
    assert 45.0 <= start <= 55.0


# --- the pipeline -------------------------------------------------------------------------------


async def test_off_the_pipeline_sends_what_it_sent_before() -> None:
    ctx = make_ctx()
    final = await run_pipeline(ctx, INPUT)
    req = ctx.providers.music.requests[0]  # type: ignore[attr-defined]
    assert req.style_tags == final["blueprint"].style_tags
    assert final["generation"].caption_mode == "controlled"
    assert final["generation"].reference_asset_id is None


async def test_auto_mood_drops_the_mood_and_the_curve_and_sends_a_free_caption() -> None:
    ctx = make_ctx()
    final = await run_pipeline(ctx, INPUT.model_copy(update={"auto_mood": True}))
    direction_prompt = next(p for t, p in ctx.providers.llm.calls if t == "direction")  # type: ignore[attr-defined]
    assert "### Mood controls" not in direction_prompt
    assert {s.energy for s in final["blueprint"].sections} == {0.5}
    req = ctx.providers.music.requests[0]  # type: ignore[attr-defined]
    assert req.style_tags == free_caption(final["direction"])
    assert final["generation"].caption_mode == "free"


async def test_auto_length_uses_the_plans_own_length_not_the_slider() -> None:
    """D-153: the owner's 240 s maximum needs a number, and ACE-Step's own auto length has no
    maximum at ca1e85f. So Auto length sends the planner's own length for the lyrics, at most
    240 s."""
    ctx = make_ctx()
    final = await run_pipeline(ctx, INPUT.model_copy(update={"auto_length": True}))
    assert not any("rescaled" in a for a in final["blueprint"].adjustments)  # not to the slider
    prompts = dict(ctx.providers.llm.calls)  # type: ignore[attr-defined]
    assert "let the lyrics and the structure decide" in prompts["direction"]
    assert "at most 240 s" in prompts["direction"]
    total = final["blueprint"].total_duration_s
    assert total != INPUT.target_duration_s  # the mock plan's 112 s, not the slider's 120 s
    assert all(r.duration_s == total for r in ctx.providers.music.requests)  # type: ignore[attr-defined]


async def test_auto_length_never_goes_past_240_seconds() -> None:
    from omu.pipeline.schemas import Section

    def long_plan(prompt: str) -> Blueprint:
        bp = blueprint(prompt)
        sections = [
            Section(name=f"S{i}", kind="verse", duration_s=60, energy=0.5) for i in range(6)
        ]
        return bp.model_copy(update={"sections": sections})

    ctx = make_ctx()
    object.__setattr__(ctx.providers, "llm", MockLLM({**MOCK_RESPONDERS, Blueprint: long_plan}))
    final = await run_pipeline(ctx, INPUT.model_copy(update={"auto_length": True}))
    assert final["blueprint"].total_duration_s <= MAX_AUTO_LENGTH_S == 240
    assert any("240" in a for a in final["blueprint"].adjustments)


async def test_inspire_builds_the_caption_from_the_references_and_sends_the_main_one() -> None:
    ctx = make_ctx()
    store = store_of(ctx)
    a = store.add_upload(AssetKind.REFERENCE_UPLOAD, _wav([(40, 0.3)]))
    b = store.add_upload(AssetKind.REFERENCE_UPLOAD, _wav([(40, 0.3)]))
    inp = GenerationInput(
        prompt="",
        lyrics="Headlights blur, I'm holding on",
        reference_asset_ids=[a, b],
        inspire=True,
        inspire_reference_index=1,
    )
    final = await run_pipeline(
        ctx, inp
    )  # ctx.use_reference_audio stays False: inspire sends anyway
    reqs = ctx.providers.music.requests  # type: ignore[attr-defined]
    analyses = final["reference_analysis"].references  # type: ignore[union-attr]
    assert reqs[0].style_tags == reference_caption(analyses, main=1)
    assert all(r.reference_audio for r in reqs) and len({r.reference_audio for r in reqs}) == 1
    gen = final["generation"]
    assert gen.caption_mode == "reference" and gen.reference_asset_id == b
    cand = next(iter(store.candidates.values()))
    assert cand["provider_meta"]["reference_asset_id"] == str(b)
    direction_prompt = next(p for t, p in ctx.providers.llm.calls if t == "direction")  # type: ignore[attr-defined]
    assert "take the style from the reference tracks" in direction_prompt
