"""Stage 1 — Direction agent: user prompt + lyrics + mood + references -> creative brief."""

from __future__ import annotations

from omu.db.models.enums import Stage
from omu.pipeline.nodes._common import (
    UNTRUSTED_INPUT_NOTE,
    StageResult,
    block,
    describe_mood,
    stage_node,
)
from omu.pipeline.rules import drop_invented_references, reference_problems
from omu.pipeline.schemas import CreativeBrief
from omu.pipeline.state import PipelineContext, PipelineState

SYSTEM = f"""You are the creative director for a music production team. Turn a user's description \
of a song into a precise, producible creative brief: genre, mood, tempo range, structure, vocal \
style, instrumentation, and what to honor from any references. Be specific and musical; prefer \
concrete production language over adjectives. If the user gave no lyrics and implies an \
instrumental, set vocal_style to null. If past songs from this user are shown, use them only \
as a hint of their taste — the current request wins. references_to_honor lists only references \
the user actually gave (their own words, or attached reference tracks); never add artists, \
songs, composers or albums the user didn't name. Describe sounds in musical terms instead. \
{UNTRUSTED_INPUT_NOTE}"""


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    inp = state["input"]
    providers = ctx.providers

    [query] = await providers.embedder.embed([inp.prompt])
    taste = await providers.memory.search(ctx.store.workspace_id, query, limit=3)
    past = [hit.payload.get("summary", "") for hit in taste if hit.score > 0.3]

    prompt = "".join(
        [
            block(
                "User request",
                inp.prompt.strip() or "(no description: take the style from the reference tracks)",
            ),
            block("Lyrics", inp.lyrics),
            block("Lyrics language", _language(inp.language)),
            block("Mood controls", None if inp.auto_mood else describe_mood(inp.mood)),
            block("Reference tracks attached", f"{len(inp.reference_asset_ids)} file(s)")
            if inp.reference_asset_ids
            else "",
            block("Sample attached", "yes") if inp.sample_asset_id else "",
            block(
                "Target duration (seconds)",
                "free: let the lyrics and the structure decide (at most 240 s)"
                if inp.auto_length
                else str(inp.target_duration_s),
            ),
            block("This user's recent songs (taste memory)", past) if past else "",
            block("Previous brief", state.get("direction")),
            block("Revision requested by the user", inp.instruction),
        ]
    )
    # What the user wrote (plus references a previous brief already carried): the only
    # source that names in references_to_honor may come from.
    previous = state.get("direction")
    user_text = "\n".join(
        [x for x in (inp.prompt, inp.lyrics, inp.instruction) if x]
        + (previous.references_to_honor if previous else [])
    )
    result = await providers.llm.structured(
        system=SYSTEM,
        prompt=prompt,
        schema=CreativeBrief,
        task="direction",
        check=lambda b: reference_problems(b, user_text),
    )
    brief = result.value.model_copy(update={"adjustments": []})
    if result.unresolved:
        brief, dropped = drop_invented_references(brief, user_text)
        if dropped:
            brief.adjustments.append(
                f"removed {dropped} reference(s) naming artists or works the user never mentioned"
            )
    if brief.tempo_min > brief.tempo_max:
        brief = brief.model_copy(
            update={"tempo_min": brief.tempo_max, "tempo_max": brief.tempo_min}
        )
    return StageResult(brief, usage=[result.usage])


node = stage_node(Stage.DIRECTION, run)


def _language(code: str | None) -> str | None:
    from omu.languages import VOCAL_LANGUAGES

    return f"{VOCAL_LANGUAGES[code]} ({code})" if code else None
