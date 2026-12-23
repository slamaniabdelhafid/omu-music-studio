"""Stage 4 — Blueprint agent: sections, durations, bpm, key, arrangement."""

from __future__ import annotations

from functools import partial

from omu.db.models.enums import Stage
from omu.pipeline.nodes._common import UNTRUSTED_INPUT_NOTE, StageResult, block, stage_node
from omu.pipeline.rules import (
    caption_bpm_conflicts,
    enforce_fidelity,
    fidelity_problems,
    lyrics_problems,
    missing_lyric_lines,
    place_lyrics,
    rescale_durations,
    strip_lyrics,
    strip_tempo_key_tags,
    tempo_key_problems,
    user_sets_tempo,
)
from omu.pipeline.schemas import Blueprint
from omu.pipeline.state import PipelineContext, PipelineState

SYSTEM = f"""You are an arranger. Produce the song's structural blueprint from the creative brief: \
an ordered list of sections with durations in seconds, an energy curve (0-1 per section), \
arrangement notes per section, and lyrics assigned to sections when lyrics are given (keep the \
user's lyrics verbatim, in their original script, in the sections' `lyrics` fields; do not \
invent lyrics if none are given). Choose one bpm inside the brief's tempo range and one key; if \
a reference analysis is given, use its tempo and key, and if a sample is given, use its tempo \
(or exactly half or double it), unless the user asked otherwise. Section durations must sum to \
the target duration. style_tags are short comma-free tags for a text-to-music model (genre, \
instruments, mood, vocal type), never tempo, BPM, key or time signature: those have their own \
fields. {UNTRUSTED_INPUT_NOTE}"""


# Auto length's maximum (owner, 2026-12-06, D-153). A maximum needs a number, and ACE-Step's own
# auto length has no maximum at ca1e85f, so Auto length sends the plan's own length.
MAX_AUTO_LENGTH_S = 240


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    inp = state["input"]
    brief = state["direction"]
    reference = state.get("reference_analysis")
    sample = state.get("sample_analysis")
    ref = next((r for r in reference.references if r.bpm or r.key), None) if reference else None
    # Only the user's own words can override the reference's or the sample's tempo and key.
    user_text = "\n".join(x for x in (inp.prompt, inp.instruction) if x)
    ref_bpm = ref.bpm if ref else None
    sample_bpm = sample.bpm if sample else None
    problems = partial(
        fidelity_problems,
        reference_bpm=ref_bpm,
        reference_key=ref.key if ref else None,
        sample_bpm=sample_bpm,
        user_text=user_text,
    )
    enforce = partial(
        enforce_fidelity,
        reference_bpm=ref_bpm,
        reference_key=ref.key if ref else None,
        sample_bpm=sample_bpm,
        user_text=user_text,
    )

    def check(bp: Blueprint) -> list[str]:
        return lyrics_problems(bp, inp.lyrics) + problems(bp) + tempo_key_problems(bp)

    prompt = "".join(
        [
            block("Creative brief", brief),
            block(
                "Target duration (seconds)",
                "free: let the lyrics and the structure decide (at most 240 s): "
                "choose section lengths that fit the lyrics"
                if inp.auto_length
                else str(inp.target_duration_s),
            ),
            block("Lyrics", inp.lyrics),
            block("Lyrics language (write any new lyrics in it)", _language(inp.language)),
            block("Reference analysis", reference),
            block("Sample placement", sample),
            block("Previous blueprint", state.get("blueprint")),
            block("Revision requested by the user", inp.instruction),
        ]
    )
    result = await ctx.providers.llm.structured(
        system=SYSTEM, prompt=prompt, schema=Blueprint, task="blueprint", check=check
    )
    blueprint = result.value.model_copy(update={"adjustments": []})
    notes: list[str] = []

    # Fallbacks, in code, for whatever the correction turn didn't fix.
    if inp.lyrics and missing_lyric_lines(blueprint, inp.lyrics):
        blueprint = place_lyrics(blueprint, inp.lyrics)
        notes.append("the user's lyrics were missing from the plan; placed them by section")
    if not inp.lyrics:
        blueprint, stripped = strip_lyrics(blueprint)
        if stripped:
            notes.append(f"removed lyrics from {stripped} section(s): the user gave none")
    blueprint, fixed = enforce(blueprint)
    notes += fixed
    # Keep the plan inside what the brief allowed; LLMs drift on numeric constraints. A
    # reference's or sample's tempo wins over the brief's range (rule 6, D-052).
    tempo_pinned = bool(ref_bpm or sample_bpm) and not user_sets_tempo(user_text)
    bpm = min(max(blueprint.bpm, brief.tempo_min), brief.tempo_max)
    if bpm != blueprint.bpm and not tempo_pinned:
        blueprint = blueprint.model_copy(update={"bpm": bpm})
    if not inp.auto_length:
        blueprint, rescaled = rescale_durations(blueprint, inp.target_duration_s)
        if rescaled:
            notes.append(rescaled)
    elif blueprint.total_duration_s > MAX_AUTO_LENGTH_S:
        # Auto length (D-149, D-153): the plan's own length, held to the owner's maximum
        blueprint, rescaled = rescale_durations(blueprint, MAX_AUTO_LENGTH_S)
        if rescaled:
            notes.append(f"{rescaled}: Auto length's maximum")
    if inp.auto_mood:  # Auto mood (D-148): no energy curve; ACE-Step never received it anyway
        flat = [s.model_copy(update={"energy": 0.5}) for s in blueprint.sections]
        blueprint = blueprint.model_copy(update={"sections": flat})
    # Tempo, key and metre belong in their own fields, not in the caption (D-142).
    conflicts = caption_bpm_conflicts(blueprint.style_tags, blueprint.bpm)
    notes += [f"{c}, but the plan is {blueprint.bpm} bpm" for c in conflicts]
    tags, removed = strip_tempo_key_tags(blueprint.style_tags)
    if removed:
        blueprint = blueprint.model_copy(update={"style_tags": tags})
        notes.append(f"removed tempo/key words from the style tags: {', '.join(removed)}")
    blueprint.adjustments.extend(notes)
    return StageResult(blueprint, usage=[result.usage])


node = stage_node(Stage.BLUEPRINT, run)


def _language(code: str | None) -> str | None:
    from omu.languages import VOCAL_LANGUAGES

    return f"{VOCAL_LANGUAGES[code]} ({code})" if code else None
