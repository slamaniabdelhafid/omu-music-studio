"""LangGraph state and runtime context for the generation pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from omu.db.models.enums import Stage
from omu.pipeline.schemas import (
    Blueprint,
    CreativeBrief,
    CriticOutput,
    GenerationInput,
    GenerationOutput,
    MasterOutput,
    MixOutput,
    ReferenceAnalysisOutput,
    RegenerationPlan,
    SampleAnalysis,
    SelectionOutput,
)
from omu.pipeline.store import PipelineStore
from omu.providers.registry import Providers


class PipelineState(TypedDict, total=False):
    """Keys after `input` are named exactly like `Stage` values — one per stage's output.
    On regeneration, stages before the entry stage arrive pre-filled from the parent run."""

    input: GenerationInput
    entry_stage: Stage
    regeneration: RegenerationPlan | None
    previous_selected_index: int | None

    direction: CreativeBrief
    reference_analysis: ReferenceAnalysisOutput | None
    sample_analysis: SampleAnalysis | None
    blueprint: Blueprint
    generation: GenerationOutput
    critic: CriticOutput
    selection: SelectionOutput
    mixing: MixOutput
    mastering: MasterOutput


@dataclass(frozen=True)
class PipelineContext:
    """Injected via LangGraph's runtime context — never stored in state."""

    providers: Providers
    store: PipelineStore
    candidates_per_generation: int = 3
    critic_pass_mark: float | None = None  # CRITIC_PASS_MARK (D-143): recorded, not acted on
    use_reference_audio: bool = False  # ACESTEP_USE_REFERENCE_AUDIO (D-145)
