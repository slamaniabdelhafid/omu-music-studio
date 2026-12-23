"""Stage 9 — Mastering agent: genre-appropriate loudness target, then master the mix."""

from __future__ import annotations

import asyncio

from omu import vocal_fx
from omu.db.models.enums import AssetKind, Stage
from omu.pipeline.nodes._common import UNTRUSTED_INPUT_NOTE, StageResult, block, stage_node
from omu.pipeline.schemas import MasterOutput, MasterPlan
from omu.pipeline.state import PipelineContext, PipelineState

# Guard rails on the LLM's choice: streaming-normalized masters rarely benefit from going
# louder than -7 LUFS integrated or quieter than -16.
LUFS_FLOOR, LUFS_CEILING = -16.0, -7.0

SYSTEM = f"""You are a mastering engineer. Choose an integrated loudness target (LUFS) and \
true-peak ceiling appropriate to the genre and dynamics of the brief (e.g. dense EDM/trap louder, \
acoustic/jazz/ambient more dynamic), plus brief tonal EQ intent. {UNTRUSTED_INPUT_NOTE}"""


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    p, store = ctx.providers, ctx.store
    mix = state["mixing"]
    mix_audio = await store.load_audio(mix.mix_asset_id)
    features = await p.analyzer.analyze(mix_audio)

    prompt = "".join(
        [
            block("Creative brief", state["direction"]),
            block(
                "Mix measurements",
                {
                    "loudness_lufs": features.loudness_lufs,
                    "true_peak_dbtp": features.true_peak_db,
                    "crest_factor_db": features.crest_db,
                    "band_balance_db_of_total": features.band_db or None,
                },
            ),
            block("Revision requested by the user", state["input"].instruction),
        ]
    )
    result = await p.llm.structured(
        system=SYSTEM, prompt=prompt, schema=MasterPlan, task="mastering"
    )
    plan = result.value
    target = min(max(plan.target_lufs, LUFS_FLOOR), LUFS_CEILING)
    if target != plan.target_lufs:
        plan = plan.model_copy(update={"target_lufs": target})

    mastered = await p.processor.master(
        mix_audio, target_lufs=plan.target_lufs, true_peak_db=plan.true_peak_db
    )
    data = mastered.data
    if mix.voice is not None:  # sung in the owner's voice: the file says so (D-172)
        data = await asyncio.to_thread(vocal_fx.tag_wav, data, mix.voice.disclosure)
    master_id = await store.save_audio(
        kind=AssetKind.MASTER,
        data=data,
        content_type="audio/wav",
        duration_s=features.duration_s,
        source_asset_id=mix.mix_asset_id,
        meta={"plan": plan.model_dump(mode="json")},
    )
    return StageResult(
        MasterOutput(plan=plan, master_asset_id=master_id, measured_lufs=mastered.loudness_lufs),
        usage=[result.usage],
    )


node = stage_node(Stage.MASTERING, run)
