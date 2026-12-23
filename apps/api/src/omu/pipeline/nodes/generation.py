"""Stage 5 — Generation agent: N candidates from the music model (never collapsed to one)."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Literal

from omu.db.models.enums import AssetKind, Stage
from omu.pipeline.captions import free_caption, reference_caption
from omu.pipeline.nodes._common import StageResult, stage_node
from omu.pipeline.schemas import GeneratedCandidate, GenerationOutput
from omu.pipeline.state import PipelineContext, PipelineState
from omu.providers.acestep_prompt import acestep_lyrics
from omu.providers.music import MusicRequest
from omu.providers.reference_excerpt import reference_excerpt


def candidate_seed(generation_id: object, index: int) -> int:
    digest = hashlib.sha256(f"{generation_id}:{index}".encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF  # fits Postgres INTEGER


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    inp, blueprint = state["input"], state["blueprint"]
    p, store = ctx.providers, ctx.store

    lora_key = await store.voice_lora_key(inp.voice_profile_id) if inp.voice_profile_id else None
    sections = [s.model_dump() for s in blueprint.sections]
    # Standard ACE-Step tags, never the free-form section names (D-142).
    lyrics = (
        acestep_lyrics(sections, inp.lyrics)
        if any(s.lyrics for s in blueprint.sections)
        else inp.lyrics
    )

    ref_id, reference = await _reference_excerpt(state, ctx)
    caption, mode = _caption(state)

    async def one(index: int) -> GeneratedCandidate:
        seed = candidate_seed(store.generation_id, index)
        audio = await p.music.generate(
            MusicRequest(
                style_tags=caption,
                lyrics=lyrics,
                duration_s=blueprint.total_duration_s,
                bpm=blueprint.bpm,
                key=blueprint.key,
                seed=seed,
                structure=sections,
                voice_lora_key=lora_key,
                language=inp.language,
                reference_audio=reference,
                time_signature=blueprint.time_signature,
            )
        )
        asset_id = await store.save_audio(
            kind=AssetKind.CANDIDATE_AUDIO,
            data=audio.data,
            content_type=audio.content_type,
            duration_s=audio.duration_s,
            meta=audio.meta,
        )
        candidate_id = await store.create_candidate(
            index=index,
            seed=seed,
            audio_asset_id=asset_id,
            duration_s=audio.duration_s,
            provider_meta=audio.meta
            | ({"reference_asset_id": str(ref_id)} if ref_id else {})
            | {"caption_mode": mode},
        )
        return GeneratedCandidate(
            index=index,
            candidate_id=candidate_id,
            audio_asset_id=asset_id,
            seed=seed,
            duration_s=audio.duration_s,
        )

    # The provider is responsible for its own concurrency limits on the GPU host.
    # A TaskGroup, not gather: if one take fails, its siblings are cancelled and awaited before
    # the error leaves this stage, so no take keeps generating (GPU time) or writes candidates
    # for a run that's about to be marked failed. A sibling cancelled mid-save rolls back its
    # row; an audio object it already stored can be left in storage without a row.
    try:
        async with asyncio.TaskGroup() as group:
            n = min(inp.takes or ctx.candidates_per_generation, ctx.candidates_per_generation)
            tasks = [group.create_task(one(i)) for i in range(n)]
    except ExceptionGroup as failures:
        # Report the take's own error (what failed), not the group wrapper.
        raise failures.exceptions[0] from failures
    return StageResult(
        GenerationOutput(
            candidates=[t.result() for t in tasks],
            caption_mode=mode,
            caption=caption,
            reference_asset_id=ref_id,
        )
    )


def _main_reference(state: PipelineState) -> int:
    inp = state["input"]
    if inp.inspire and inp.inspire_reference_index is not None:
        return inp.inspire_reference_index
    return 0  # the first reference: the owner's order


def _caption(state: PipelineState) -> tuple[list[str], Literal["controlled", "free", "reference"]]:
    """What the music model is told about the style (D-148, D-150)."""
    inp = state["input"]
    analysis = state.get("reference_analysis")
    if inp.inspire and analysis is not None and analysis.references:
        tags = reference_caption(analysis.references, main=_main_reference(state))
        if tags:
            return tags, "reference"
    if inp.auto_mood:
        return free_caption(state["direction"]), "free"
    return state["blueprint"].style_tags, "controlled"


async def _reference_excerpt(
    state: PipelineState, ctx: PipelineContext
) -> tuple[uuid.UUID | None, bytes | None]:
    """A reference's loudest 30 s: always in Inspire mode (the owner chose it for this song,
    D-150), otherwise the first reference only with ACESTEP_USE_REFERENCE_AUDIO (D-145)."""
    inp = state["input"]
    analysis = state.get("reference_analysis")
    if analysis is None or not analysis.references:
        return None, None
    if not (inp.inspire or ctx.use_reference_audio):
        return None, None
    ref = analysis.references[_main_reference(state)]
    data = await ctx.store.load_audio(ref.asset_id)
    return ref.asset_id, await asyncio.to_thread(reference_excerpt, data, ref.sections)


node = stage_node(Stage.GENERATION, run)
