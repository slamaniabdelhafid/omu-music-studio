"""The generation pipeline as an explicit LangGraph state machine.

    START ─(entry_stage)─▶ direction ▶ reference_analysis ▶ sample_analysis ▶ blueprint
          ▶ generation ▶ critic ▶ selection ▶ mixing ▶ mastering ▶ END

A fresh song enters at `direction`. A regeneration enters at whichever stage the router
chose; every earlier stage is pre-filled from the parent run and recorded as `inherited`.
"""

from __future__ import annotations

from functools import lru_cache
from itertools import pairwise
from typing import Any

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from omu.db.models.enums import STAGE_ORDER, Stage, StageStatus
from omu.pipeline.nodes import (
    blueprint,
    critic,
    direction,
    generation,
    mastering,
    mixing,
    references,
    sample,
    selection,
)
from omu.pipeline.schemas import GenerationInput, RegenerationPlan
from omu.pipeline.state import PipelineContext, PipelineState

NODES = {
    Stage.DIRECTION: direction.node,
    Stage.REFERENCE_ANALYSIS: references.node,
    Stage.SAMPLE_ANALYSIS: sample.node,
    Stage.BLUEPRINT: blueprint.node,
    Stage.GENERATION: generation.node,
    Stage.CRITIC: critic.node,
    Stage.SELECTION: selection.node,
    Stage.MIXING: mixing.node,
    Stage.MASTERING: mastering.node,
}
assert tuple(NODES) == STAGE_ORDER

# Stages that may legitimately have no output (skipped when no reference/sample was given).
OPTIONAL_STAGES = {Stage.REFERENCE_ANALYSIS, Stage.SAMPLE_ANALYSIS}


@lru_cache
def build_graph() -> Any:
    graph = StateGraph(PipelineState, context_schema=PipelineContext)
    for stage, node in NODES.items():
        graph.add_node(stage.value, node)
    graph.add_conditional_edges(
        START, lambda state: state["entry_stage"].value, [s.value for s in STAGE_ORDER]
    )
    for a, b in pairwise(STAGE_ORDER):
        graph.add_edge(a.value, b.value)
    graph.add_edge(STAGE_ORDER[-1].value, END)
    return graph.compile()


class InvalidEntry(ValueError):
    pass


async def run_pipeline(
    ctx: PipelineContext,
    inp: GenerationInput,
    *,
    entry_stage: Stage = Stage.DIRECTION,
    inherited: dict[Stage, BaseModel | None] | None = None,
    regeneration: RegenerationPlan | None = None,
    previous_selected_index: int | None = None,
) -> PipelineState:
    """Run the pipeline from `entry_stage`. Raises StageFailed if any stage fails (the
    failing stage has already been persisted with status=failed)."""
    inherited = inherited or {}
    before = STAGE_ORDER[: STAGE_ORDER.index(entry_stage)]
    missing = [s for s in before if s not in OPTIONAL_STAGES and inherited.get(s) is None]
    if missing:
        raise InvalidEntry(f"entering at {entry_stage.value} needs outputs for {missing}")

    initial: dict[str, Any] = {
        "input": inp,
        "entry_stage": entry_stage,
        "regeneration": regeneration,
        "previous_selected_index": previous_selected_index,
    }
    for stage in before:
        output = inherited.get(stage)
        initial[stage.value] = output
        status = StageStatus.INHERITED if output is not None else StageStatus.SKIPPED
        await ctx.store.save_stage(stage, status, output, [], 0)

    final: PipelineState = await build_graph().ainvoke(initial, context=ctx)
    return final
