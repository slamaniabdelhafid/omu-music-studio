"""Stage 6 — Critic agent: score every candidate against the brief.

An LLM can't listen, so the critic judges *measured* evidence per candidate: tempo, key,
loudness, dynamics, spectral balance, width, coarse structure, and a transcript of the vocals
(D-055). It still can't hear (D-011): a listening critic is Phase 6. The overall score is
computed from the per-dimension scores in code, never taken from the LLM.
"""

from __future__ import annotations

from omu.db.models.enums import Stage
from omu.lyrics_metric import intended_lyrics, lyric_error
from omu.observability import get_logger
from omu.pipeline.nodes._common import StageResult, block, stage_node
from omu.pipeline.schemas import CandidateScore, CriticOutput, LyricAccuracy
from omu.pipeline.state import PipelineContext, PipelineState

log = get_logger("omu.critic")

SYSTEM = """You are a demanding A&R critic. For each candidate take, score 0-10 on: \
mood_adherence, genre_adherence, structural_coherence (does the measured structure follow the \
blueprint?), reference_adherence (only if references were given, else null), vocal_quality \
(only if the brief has vocals, else null; judge intelligibility of the transcript against the \
intended lyrics; lyric_error_rate is that comparison measured in code: 0 = every word heard, \
1 or more = none; Whisper itself errs on singing, so treat it as evidence). Penalize \
tempo/key drift from the blueprint; a measured tempo of exactly \
half or double the plan is usually the tempo detector, not the take. Use dynamics (crest \
factor), brightness and band balance as evidence of genre and mood fit. Return one score \
object per candidate, using the candidate's index, with a one-or-two sentence critique each. \
Be discriminating: candidates should rarely tie."""


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    p, store = ctx.providers, ctx.store
    brief, blueprint = state["direction"], state["blueprint"]
    candidates = state["generation"].candidates
    has_vocals = brief.vocal_style is not None

    intended = intended_lyrics([s.model_dump() for s in blueprint.sections], state["input"].lyrics)
    accuracy: list[LyricAccuracy] = []
    evidence = []
    for c in candidates:
        audio = await store.load_audio(c.audio_asset_id)
        f = await p.analyzer.analyze(audio)
        transcript = (await p.transcriber.transcribe(audio)).text if has_vocals else None
        err = lyric_error(intended, transcript) if has_vocals else None
        if err is not None:
            accuracy.append(
                LyricAccuracy(
                    index=c.index,
                    rate=err.rate,
                    unit=err.unit,
                    reference_length=err.reference_length,
                )
            )
        evidence.append(
            block(
                f"Candidate {c.index}",
                {
                    "measured_bpm": f.bpm,
                    "measured_key": f.key,
                    "loudness_lufs": f.loudness_lufs,
                    "true_peak_dbtp": f.true_peak_db,
                    "crest_factor_db": f.crest_db,
                    "spectral_centroid_hz": f.spectral_centroid_hz,
                    "band_balance_db_of_total": f.band_db or None,
                    "stereo_width": f.stereo_width,
                    "detected_sections": f.sections,
                    "duration_s": f.duration_s,
                    "vocal_transcript": transcript,
                    "lyric_error_rate": (
                        {"rate": err.rate, "unit": err.unit} if err is not None else None
                    ),
                },
            )
        )

    prompt = "".join(
        [
            block("Creative brief", brief),
            block("Blueprint", blueprint),
            block("Reference analysis", state.get("reference_analysis")),
            *evidence,
        ]
    )
    result = await p.llm.structured(
        system=SYSTEM, prompt=prompt, schema=CriticOutput, task="critic"
    )

    by_index = {s.index: s for s in result.value.scores}
    missing = {c.index for c in candidates} - set(by_index)
    if missing:
        raise ValueError(f"critic returned no score for candidates {sorted(missing)}")
    if not state["input"].reference_asset_ids:
        by_index = {
            i: s.model_copy(update={"reference_adherence": None}) for i, s in by_index.items()
        }
    if not has_vocals:
        by_index = {i: s.model_copy(update={"vocal_quality": None}) for i, s in by_index.items()}

    scores: list[CandidateScore] = [by_index[c.index] for c in candidates]
    await store.save_scores({c.candidate_id: by_index[c.index] for c in candidates})
    mark = ctx.critic_pass_mark
    below = None if mark is None else max(s.overall for s in scores) < mark
    if below:  # proposed (D-143): recorded and logged; a re-roll is the owner's later call
        log.warning("critic.best_below_pass_mark", pass_mark=mark)
    output = CriticOutput(
        scores=scores, lyric_accuracy=accuracy, pass_mark=mark, best_below_pass_mark=below
    )
    return StageResult(output, usage=[result.usage])


node = stage_node(Stage.CRITIC, run)
