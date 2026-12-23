"""Stage 3 — Sample analysis: usable stems and where the sample sits in the arrangement."""

from __future__ import annotations

from omu.db.models.enums import AssetKind, Stage, StageStatus
from omu.pipeline.nodes._common import UNTRUSTED_INPUT_NOTE, StageResult, block, stage_node
from omu.pipeline.schemas import SampleAnalysis, SamplePlacement
from omu.pipeline.state import PipelineContext, PipelineState

SYSTEM = f"""You are a producer deciding how to flip a sample. Given the creative brief and \
measured features of the sample and its separated stems, choose which stems are usable and which \
section of the song the sample should anchor (target_section, e.g. "intro", "chorus", "drop"). \
Explain the flip briefly in usage_notes. {UNTRUSTED_INPUT_NOTE}"""


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    inp = state["input"]
    if inp.sample_asset_id is None:
        return StageResult(None, status=StageStatus.SKIPPED)

    p, store = ctx.providers, ctx.store
    audio = await store.load_audio(inp.sample_asset_id)
    features = await p.analyzer.analyze(audio)
    stems = await p.separator.separate(audio)
    stem_features = {name: await p.analyzer.analyze(data) for name, data in stems.items()}
    stem_ids = {
        name: await store.save_audio(
            kind=AssetKind.STEM,
            data=data,
            content_type="audio/wav",
            source_asset_id=inp.sample_asset_id,
            stem_name=name,
        )
        for name, data in stems.items()
    }

    prompt = "".join(
        [
            block("Creative brief", state["direction"]),
            block(
                "Sample features",
                {"bpm": features.bpm, "key": features.key, "duration_s": features.duration_s},
            ),
            block(
                "Stems", {n: {"loudness_lufs": f.loudness_lufs} for n, f in stem_features.items()}
            ),
            "\n".join(f"Stem: {name}" for name in stems) + "\n",
        ]
    )
    result = await p.llm.structured(
        system=SYSTEM, prompt=prompt, schema=SamplePlacement, task="sample_analysis"
    )
    placement = result.value
    usable = [s for s in placement.usable_stems if s in stems] or list(stems)
    return StageResult(
        SampleAnalysis(
            asset_id=inp.sample_asset_id,
            bpm=features.bpm,
            key=features.key,
            usable_stems=usable,
            stem_asset_ids={n: stem_ids[n] for n in usable},
            target_section=placement.target_section,
            usage_notes=placement.usage_notes,
        ),
        usage=[result.usage],
    )


node = stage_node(Stage.SAMPLE_ANALYSIS, run)
