"""Stage 2 — Reference analysis: stems, tempo/key/structure, vocal transcript, style memory."""

from __future__ import annotations

import asyncio

from omu.db.models.enums import AssetKind, Stage, StageStatus
from omu.pipeline.captions import stem_levels, traits_from
from omu.pipeline.nodes._common import StageResult, stage_node
from omu.pipeline.schemas import ReferenceAnalysis, ReferenceAnalysisOutput
from omu.pipeline.state import PipelineContext, PipelineState


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    inp = state["input"]
    if not inp.reference_asset_ids:
        return StageResult(None, status=StageStatus.SKIPPED)

    p, store = ctx.providers, ctx.store
    analyses: list[ReferenceAnalysis] = []
    similar: list[str] = []
    for asset_id in inp.reference_asset_ids:
        audio = await store.load_audio(asset_id)
        features = await p.analyzer.analyze(audio)
        stems = await p.separator.separate(audio)
        levels = await asyncio.to_thread(stem_levels, stems)
        stem_ids = {
            name: await store.save_audio(
                kind=AssetKind.STEM,
                data=data,
                content_type="audio/wav",
                source_asset_id=asset_id,
                stem_name=name,
            )
            for name, data in stems.items()
        }
        transcript = None
        if "vocals" in stems:
            transcript = (await p.transcriber.transcribe(stems["vocals"])).text or None

        summary = (
            f"{features.bpm:.0f} bpm, {features.key}, sections: {' / '.join(features.sections)}"
            if features.bpm
            else f"key {features.key}"
        )
        # Text-feature embedding for v1; an audio-native embedding (e.g. CLAP) is a Phase 4
        # quality upgrade — see DECISIONS D-011.
        [vector] = await p.embedder.embed(
            [summary + (f" lyrics: {transcript}" if transcript else "")]
        )
        similar += [
            h.payload.get("summary", "")
            for h in await p.memory.search(store.workspace_id, vector, limit=3)
            if h.score > 0.3
        ]
        await p.memory.upsert(
            store.workspace_id, asset_id, vector, {"type": "reference", "summary": summary}
        )
        analyses.append(
            ReferenceAnalysis(
                asset_id=asset_id,
                bpm=features.bpm,
                key=features.key,
                sections=features.sections,
                stem_asset_ids=stem_ids,
                transcript=transcript,
                style_summary=summary,
                traits=traits_from(features, levels),  # for Inspire mode's caption (D-150)
            )
        )
    return StageResult(
        ReferenceAnalysisOutput(
            references=analyses, similar_past_songs=list(dict.fromkeys(similar))
        )
    )


node = stage_node(Stage.REFERENCE_ANALYSIS, run)
