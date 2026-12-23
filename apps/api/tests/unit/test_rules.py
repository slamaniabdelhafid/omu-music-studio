# ruff: noqa: RUF001  (the Arabic dialect lyrics are written in Arabic script on purpose)
"""The model-independent direction/blueprint rules (D-052), and the agents applying them."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import BaseModel

from omu.pipeline.nodes import blueprint as blueprint_node
from omu.pipeline.nodes import direction as direction_node
from omu.pipeline.rules import (
    MIN_SECTION_S,
    enforce_fidelity,
    fidelity_problems,
    invented_names,
    lyric_lines,
    lyrics_problems,
    missing_lyric_lines,
    parse_key,
    place_lyrics,
    rescale_durations,
    strip_lyrics,
)
from omu.pipeline.schemas import (
    Blueprint,
    CreativeBrief,
    GenerationInput,
    ReferenceAnalysis,
    ReferenceAnalysisOutput,
    SampleAnalysis,
    Section,
)
from omu.pipeline.state import PipelineContext, PipelineState
from omu.pipeline.store import InMemoryPipelineStore
from omu.providers.audio import (
    MockAudioAnalyzer,
    MockAudioProcessor,
    MockStemSeparator,
    MockTranscriber,
)
from omu.providers.llm import Check, LLMResult, LLMUsage
from omu.providers.memory import InMemoryStyleMemory, MockEmbedder
from omu.providers.music import MockMusicGenerator
from omu.providers.registry import Providers
from omu.providers.storage import InMemoryStorage

ARABIC = (
    "[Verse]\nكنتي فبالي من نهار شفتك\nوالقلب ديالي ما بغا ينساك\n\n"
    "[Chorus]\nآه يا الزين رجعي ليا\nقلبي مازال كيتسناك"
)


def section(name: str, kind: str, seconds: float, lyrics: str | None = None) -> Section:
    return Section(name=name, kind=kind, duration_s=seconds, energy=0.5, lyrics=lyrics)


def plan(*sections: Section, bpm: int = 120, key: str = "C major") -> Blueprint:
    return Blueprint(bpm=bpm, key=key, sections=list(sections), style_tags=["pop"])


def brief(**kw: Any) -> CreativeBrief:
    base: dict[str, Any] = {
        "genre": "rock",
        "mood_descriptors": ["driving"],
        "tempo_min": 120,
        "tempo_max": 140,
        "vocal_style": "gritty",
    }
    return CreativeBrief(**{**base, **kw})


# --- 1. "null" text -------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["null", "None", " NULL ", "n/a", ""])
def test_null_text_means_no_value(text: str) -> None:
    b = brief(vocal_style=text, key_preference=text)
    assert b.vocal_style is None and b.key_preference is None
    assert section("v", "verse", 10, lyrics=text).lyrics is None


def test_real_text_is_kept() -> None:
    assert brief(vocal_style="Nullah-style chant").vocal_style == "Nullah-style chant"


# --- 2. Given lyrics must be placed ---------------------------------------------------------------


def test_lyric_lines_drop_tags_and_blank_lines() -> None:
    assert lyric_lines(ARABIC) == [
        "كنتي فبالي من نهار شفتك",
        "والقلب ديالي ما بغا ينساك",
        "آه يا الزين رجعي ليا",
        "قلبي مازال كيتسناك",
    ]


def test_missing_lyrics_are_reported_for_a_correction_turn() -> None:
    bp = plan(section("Verse", "verse", 30), section("Chorus", "chorus", 30))
    [problem] = lyrics_problems(bp, ARABIC)
    assert "4 of the user's 4 lyric lines are missing" in problem
    assert "same script" in problem
    full = plan(
        section("Verse", "verse", 30, ARABIC.split("[Chorus]")[0]),
        section("Chorus", "chorus", 30, ARABIC.split("[Chorus]")[1]),
    )
    assert lyrics_problems(full, ARABIC) == []


def test_fallback_places_lyrics_by_section_kind_and_repeats_the_chorus() -> None:
    bp = plan(
        section("Intro", "intro", 10),
        section("Verse 1", "verse", 30),
        section("Chorus 1", "chorus", 20),
        section("Verse 2", "verse", 30),
        section("Chorus 2", "chorus", 20),
    )
    placed = place_lyrics(bp, ARABIC)
    by_name = {s.name: s.lyrics for s in placed.sections}
    assert by_name["Intro"] is None
    assert by_name["Verse 1"] == "كنتي فبالي من نهار شفتك\nوالقلب ديالي ما بغا ينساك"
    assert by_name["Chorus 1"] == by_name["Chorus 2"] == "آه يا الزين رجعي ليا\nقلبي مازال كيتسناك"
    assert by_name["Verse 2"] is None
    assert missing_lyric_lines(placed, ARABIC) == []


def test_untagged_lyrics_go_to_the_first_vocal_section() -> None:
    placed = place_lyrics(
        plan(section("Intro", "intro", 8), section("A", "verse", 30)), "la la\nlo"
    )
    assert [s.lyrics for s in placed.sections] == [None, "la la\nlo"]


# --- 3. No invented lyrics ----------------------------------------------------------------------


def test_invented_lyrics_are_stripped() -> None:
    bp, count = strip_lyrics(
        plan(section("A", "verse", 30, "In paradisum"), section("B", "chorus", 30))
    )
    assert count == 1
    assert all(s.lyrics is None for s in bp.sections)


# --- 4. Duration within 5% ----------------------------------------------------------------------


def test_durations_within_tolerance_are_untouched() -> None:
    bp = plan(section("A", "verse", 100), section("B", "chorus", 52))
    same, note = rescale_durations(bp, 150)
    assert same is bp and note is None


@pytest.mark.parametrize("target", [150, 90, 200])
def test_durations_are_rescaled_within_5_percent(target: int) -> None:
    bp = plan(
        section("Intro", "intro", 20),
        section("Verse", "verse", 30),
        section("Chorus", "chorus", 22),
        section("Bridge", "bridge", 15),
        section("Outro", "outro", 22),
        section("Tag", "outro", 4),
    )
    out, note = rescale_durations(bp, target)
    total = sum(s.duration_s for s in out.sections)
    assert abs(total - target) <= 0.05 * target
    assert note is not None and "rescaled" in note
    assert all(s.duration_s >= MIN_SECTION_S for s in out.sections)
    assert all((s.duration_s * 2).is_integer() for s in out.sections)  # 0.5 s steps


def test_short_sections_are_never_made_unreasonably_short() -> None:
    # 24 sections of 10 s squeezed to 60 s: each would be 2.5 s; they stop at the floor.
    bp = plan(*[section(f"S{i}", "verse", 10) for i in range(24)])
    out, _ = rescale_durations(bp, 60)
    assert min(s.duration_s for s in out.sections) == MIN_SECTION_S


# --- 6. Reference and sample fidelity -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("E minor", (4, "minor")),
        ("Em", (4, "minor")),
        ("e min", (4, "minor")),
        ("F# major (bright)", (6, "major")),
        ("Gb", (6, "major")),
        ("D major (vi-heavy, verses leaning B minor)", (2, "major")),
        ("D dorian", (2, "dorian")),
        (None, None),
        ("unknown", None),
    ],
)
def test_parse_key(text: str | None, expected: tuple[int, str] | None) -> None:
    assert parse_key(text) == expected


ROCK = {"reference_bpm": 148.0, "reference_key": "E minor", "sample_bpm": None}
ROCK_TEXT = "A driving alt-rock anthem. Take the energy of my reference, not its melody."


def test_rock_reference_mismatch_is_named_for_the_model() -> None:
    bp = plan(section("A", "verse", 30), bpm=138, key="E major")
    problems = fidelity_problems(bp, **ROCK, user_text=ROCK_TEXT)  # type: ignore[arg-type]
    assert len(problems) == 2
    assert "148 BPM" in problems[0] and "Use bpm 148" in problems[0]
    assert "E minor" in problems[1]
    ok = plan(section("A", "verse", 30), bpm=148, key="Em")
    assert fidelity_problems(ok, **ROCK, user_text=ROCK_TEXT) == []  # type: ignore[arg-type]


def test_rock_reference_is_clamped_in_code_after_a_failed_correction() -> None:
    bp = plan(section("A", "verse", 30), bpm=138, key="E major")
    fixed, notes = enforce_fidelity(bp, **ROCK, user_text=ROCK_TEXT)  # type: ignore[arg-type]
    assert (fixed.bpm, fixed.key) == (148, "E minor")
    assert len(notes) == 2


def test_the_users_own_words_override_the_reference() -> None:
    bp = plan(section("A", "verse", 30), bpm=120, key="A minor")
    text = "Like my reference but slower, around 120 bpm, in A minor"
    assert fidelity_problems(bp, **ROCK, user_text=text) == []  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("bpm", "ok"), [(92, True), (46, True), (184, True), (91, True), (90, False), (96, False)]
)
def test_sample_tempo_must_match_or_be_half_or_double(bpm: int, ok: bool) -> None:
    bp = plan(section("A", "verse", 30), bpm=bpm)
    kw = {"reference_bpm": None, "reference_key": None, "sample_bpm": 92.0, "user_text": "flip it"}
    assert (fidelity_problems(bp, **kw) == []) is ok  # type: ignore[arg-type]
    fixed, _ = enforce_fidelity(bp, **kw)  # type: ignore[arg-type]
    assert fixed.bpm in (bpm,) if ok else fixed.bpm in (92, 46, 184)


def test_sample_clamp_picks_the_nearest_allowed_tempo() -> None:
    kw = {"reference_bpm": None, "reference_key": None, "sample_bpm": 92.0, "user_text": ""}
    fixed, notes = enforce_fidelity(plan(section("A", "verse", 30), bpm=170), **kw)  # type: ignore[arg-type]
    assert fixed.bpm == 184 and "fit the sample" in notes[0]


# --- 5. No invented artists -----------------------------------------------------------------------


def test_invented_artists_and_titles_are_found() -> None:
    items = [
        "Bon Iver's 'Holocene' for spaciousness",
        "Sufjan Stevens' “Should Have Known Better” for intimacy",
        "The Paper Kites for warm resolution",
        "Funeral march tradition (Chopin-style dotted rhythm)",
    ]
    names = invented_names(items, "something sad but kind of hopeful")
    for name in ("Iver", "Stevens", "Should Have Known Better", "Paper", "Kites", "Chopin"):
        assert name in names


def test_the_users_own_references_and_plain_descriptions_pass() -> None:
    text = "A Moroccan Arabic love song, like a summer evening in Casablanca, a bit like Daft Punk"
    items = [
        "Casablanca summer-evening ambience",
        "Mandole as the lead voice, not a texture",
        "Moroccan chaabi groove with SP-1200/MPC-style crunch",
        "Daft Punk's filtered disco loops",
    ]
    assert invented_names(items, text) == []


# --- The agents apply the rules -------------------------------------------------------------------


class ScriptedLLM:
    """Returns scripted replies in order and runs the caller's check like the real provider:
    problems on the first reply get one more (scripted) reply; what remains is unresolved."""

    def __init__(self, *replies: BaseModel) -> None:
        self.replies = list(replies)
        self.calls = 0
        self.problems: list[list[str]] = []

    async def structured[T: BaseModel](
        self, *, system: str, prompt: str, schema: type[T], task: str, check: Check | None = None
    ) -> LLMResult[T]:
        usage = LLMUsage("test", "scripted", 1, 1)
        for attempt in range(2):
            value = schema.model_validate(self.replies[self.calls].model_dump())
            self.calls += 1
            problems = check(value) if check else []
            self.problems.append(problems)
            if not problems or attempt == 1 or self.calls >= len(self.replies):
                return LLMResult(value=value, usage=usage, unresolved=problems)
        raise AssertionError("unreachable")


def context(llm: Any) -> PipelineContext:
    providers = Providers(
        llm=llm,
        music=MockMusicGenerator(),
        storage=InMemoryStorage(),
        separator=MockStemSeparator(),
        transcriber=MockTranscriber(),
        analyzer=MockAudioAnalyzer(),
        processor=MockAudioProcessor(),
        embedder=MockEmbedder(),
        memory=InMemoryStyleMemory(),
    )
    return PipelineContext(providers=providers, store=InMemoryPipelineStore(InMemoryStorage()))


ROCK_INPUT = GenerationInput(
    prompt=ROCK_TEXT,
    lyrics="[Chorus]\nWe were burning",
    target_duration_s=200,
    reference_asset_ids=[uuid.UUID(int=1)],
)
ROCK_REFERENCE = ReferenceAnalysisOutput(
    references=[ReferenceAnalysis(asset_id=uuid.UUID(int=1), bpm=148.0, key="E minor")]
)


async def test_blueprint_correction_turn_fixes_the_reference_mismatch() -> None:
    wrong = plan(
        section("Chorus", "chorus", 100, "We were burning"),
        section("Outro", "outro", 100),
        bpm=138,
        key="E major",
    )
    right = plan(
        section("Chorus", "chorus", 100, "We were burning"),
        section("Outro", "outro", 100),
        bpm=148,
        key="E minor",
    )
    llm = ScriptedLLM(wrong, right)
    state: PipelineState = {
        "input": ROCK_INPUT,
        "direction": brief(tempo_min=128, tempo_max=142),
        "reference_analysis": ROCK_REFERENCE,
    }
    result = await blueprint_node.run(state, context(llm))
    assert llm.calls == 2 and len(llm.problems[0]) == 2
    out = result.output
    assert isinstance(out, Blueprint)
    # The reference's tempo wins over the brief's 128-142 range; nothing needed clamping.
    assert (out.bpm, out.key, out.adjustments) == (148, "E minor", [])


async def test_blueprint_clamps_in_code_and_records_it_when_the_correction_fails() -> None:
    wrong = plan(
        section("Chorus", "chorus", 75), section("Outro", "outro", 75), bpm=138, key="E major"
    )
    llm = ScriptedLLM(wrong, wrong)
    state: PipelineState = {
        "input": ROCK_INPUT,
        "direction": brief(),
        "reference_analysis": ROCK_REFERENCE,
    }
    out = (await blueprint_node.run(state, context(llm))).output
    assert isinstance(out, Blueprint)
    assert (out.bpm, out.key) == (148, "E minor")
    assert out.sections[0].lyrics == "We were burning"
    text = " | ".join(out.adjustments)
    assert "lyrics were missing" in text and "reference's 148" in text and "rescaled" in text
    assert sum(s.duration_s for s in out.sections) == pytest.approx(200, rel=0.05)


async def test_blueprint_sample_case_92_bpm() -> None:
    inp = GenerationInput(
        prompt="Flip my soul sample into boom-bap",
        sample_asset_id=uuid.UUID(int=2),
        target_duration_s=90,
    )
    sample = SampleAnalysis(
        asset_id=uuid.UUID(int=2),
        bpm=92.0,
        key="D minor",
        usable_stems=["vocals"],
        target_section="intro",
    )
    llm = ScriptedLLM(
        plan(section("Loop", "verse", 90), bpm=90), plan(section("Loop", "verse", 90), bpm=90)
    )
    state: PipelineState = {
        "input": inp,
        "direction": brief(tempo_min=84, tempo_max=94, vocal_style=None),
        "sample_analysis": sample,
    }
    out = (await blueprint_node.run(state, context(llm))).output
    assert isinstance(out, Blueprint)
    assert out.bpm == 92 and "fit the sample" in out.adjustments[0]


async def test_blueprint_strips_lyrics_invented_for_an_instrumental() -> None:
    inp = GenerationInput(prompt="euphoric funeral march, choir and brass", target_duration_s=60)
    llm = ScriptedLLM(plan(section("Procession", "verse", 60, "In paradisum"), bpm=56))
    state: PipelineState = {"input": inp, "direction": brief(tempo_min=50, tempo_max=60)}
    out = (await blueprint_node.run(state, context(llm))).output
    assert isinstance(out, Blueprint)
    assert out.sections[0].lyrics is None
    assert out.adjustments == ["removed lyrics from 1 section(s): the user gave none"]


async def test_direction_correction_then_fallback_drops_invented_references() -> None:
    inp = GenerationInput(prompt="something sad but kind of hopeful")
    invented = brief(references_to_honor=["Bon Iver's spaciousness", "warm, hopeful resolution"])
    llm = ScriptedLLM(invented, invented)
    out = (await direction_node.run({"input": inp}, context(llm))).output
    assert isinstance(out, CreativeBrief)
    assert llm.calls == 2 and "Iver" in llm.problems[0][0]
    assert out.references_to_honor == ["warm, hopeful resolution"]
    assert out.adjustments == [
        "removed 1 reference(s) naming artists or works the user never mentioned"
    ]
