"""Stage 7 — Selection: auto-pick the top-scoring take; alternates stay visible to the user.

Deterministic (no LLM): honor an explicit user choice, else on a "swap the take" regeneration
pick the best take other than the one currently used, else the top score. Takes whose audio
the owner removed (storage cleanup, D-053) are never picked.
"""

from __future__ import annotations

from omu.db.models.enums import Stage
from omu.pipeline.nodes._common import StageResult, stage_node
from omu.pipeline.schemas import SelectionOutput, SelectionReason
from omu.pipeline.state import PipelineContext, PipelineState


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    scores = state["critic"].scores
    ranking = [s.index for s in sorted(scores, key=lambda s: (-s.overall, s.index))]
    audio = {c.index: c.audio_asset_id for c in state["generation"].candidates}
    available = await ctx.store.audio_available([a for a in audio.values() if a is not None])
    playable = [i for i in ranking if audio.get(i) in available]
    if not playable:
        raise ValueError("no take with audio is left to select (all were removed)")
    preferred = state["input"].preferred_candidate_index
    previous = state.get("previous_selected_index")
    regen = state.get("regeneration")

    if preferred is not None:
        if preferred not in ranking:
            raise ValueError(f"preferred candidate {preferred} does not exist")
        if preferred not in playable:
            raise ValueError(f"take {preferred + 1}'s audio was removed in a storage cleanup")
        selected, reason = preferred, SelectionReason.USER_CHOICE
    elif regen is not None and regen.entry_stage is Stage.SELECTION and previous is not None:
        alternatives = [i for i in playable if i != previous]
        selected = alternatives[0] if alternatives else playable[0]
        reason = SelectionReason.NEXT_BEST
    else:
        selected, reason = playable[0], SelectionReason.TOP_SCORE

    return StageResult(SelectionOutput(selected_index=selected, reason=reason, ranking=ranking))


node = stage_node(Stage.SELECTION, run)
