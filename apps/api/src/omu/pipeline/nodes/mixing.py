"""Stage 8 — Mixing agent: shape the chosen take as a whole (bus processing), and keep its stems.

The generator returns one mixed take. Re-separating it and rebuilding the mix from the stems
would add separation artefacts to every song (PROJECT_REPORT 9.3), so the mix is bus
processing on the full take: EQ moves, glue compression, width and a touch of space, chosen by
the agent from measurements (D-055). The take is still separated once, here, so its stems are
stored for the Studio (Phase 4) and stem export; they are not used to build this mix.

In the owner's voice (D-162), when the song's voice profile is set up for conversion, the take
is first rebuilt: lead vocal and instrumental are separated, the vocal is converted to the
owner's voice on the GPU, cleaned up and remixed on the CPU (omu.vocal_fx), and that remix is
what the bus mix shapes. Every intermediate file is kept, with the record of how it was made.
Voice conversion switched off, or a voice model that is missing or not ready, fails this stage.
If the conversion itself fails, or its result fails vocal_fx's checks, the song keeps the
original take and says so on its page (`voice_failed`), never with the voice disclosure (D-172).
Files sung in the owner's voice carry the disclosure in their WAV comment, so downloads keep it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from omu import vocal_fx
from omu.db.models.enums import AssetKind, Stage
from omu.observability import get_logger
from omu.pipeline.nodes._common import UNTRUSTED_INPUT_NOTE, StageResult, block, stage_node
from omu.pipeline.schemas import (
    TEST_DISCLOSURE,
    VOICE_DISCLOSURE,
    GeneratedCandidate,
    MixOutput,
    MixPlan,
    VoiceRecord,
)
from omu.pipeline.state import PipelineContext, PipelineState
from omu.providers.audio import AudioFeatures, BusSettings, EqBand
from omu.providers.voice import short_reason

SYSTEM = f"""You are a mix engineer finishing a song that arrives as one mixed stereo take. You \
can't rebalance individual instruments; you shape the whole mix bus. From the creative brief and \
the take's measurements, write a mix plan: an optional high-pass (Hz), up to four EQ moves \
(low_shelf, peak or high_shelf, each within +-6 dB, with a short reason), optional glue \
compression (gentle: ratio 1-4), stereo width (0.8-1.3, 1 = unchanged) and reverb mix (0-0.25, \
usually 0-0.1 on an already-produced take). Make small, purposeful moves that serve the genre and \
mood; leave a setting at its neutral value when the measurement gives no reason to change it. \
Put a one-or-two sentence summary in bus_notes. Leave `stems` empty. {UNTRUSTED_INPUT_NOTE}"""


def _measurements(f: AudioFeatures) -> dict[str, object]:
    return {
        "integrated_lufs": f.loudness_lufs,
        "true_peak_dbtp": f.true_peak_db,
        "crest_factor_db": f.crest_db,
        "spectral_centroid_hz": f.spectral_centroid_hz,
        "band_balance_db_of_total": f.band_db or None,
        "stereo_width_side_over_mid": f.stereo_width,
        "duration_s": f.duration_s,
    }


def bus_settings(plan: MixPlan) -> BusSettings:
    comp = plan.compression
    return BusSettings(
        high_pass_hz=plan.high_pass_hz,
        eq=tuple(EqBand(e.kind, e.freq_hz, e.gain_db, e.q) for e in plan.eq),
        comp_threshold_db=comp.threshold_db if comp else 0.0,
        comp_ratio=comp.ratio if comp else 1.0,
        comp_attack_ms=comp.attack_ms if comp else 30.0,
        comp_release_ms=comp.release_ms if comp else 200.0,
        stereo_width=plan.stereo_width,
        reverb_mix=plan.reverb_mix,
    )


log = get_logger(__name__)


@dataclass
class VoiceStep:
    audio: bytes | None  # the remix; None: the original take is kept
    record: VoiceRecord | None
    failed: str | None = None


async def _in_owners_voice(
    state: PipelineState, ctx: PipelineContext, candidate: GeneratedCandidate, audio: bytes
) -> VoiceStep | None:
    profile_id = state["input"].voice_profile_id
    setup = await ctx.store.voice_setup(profile_id) if profile_id else None
    if profile_id is None or setup is None:
        return None  # no profile, or a profile used another way (a LoRA)
    voice = ctx.providers.voice
    if voice is None:
        raise RuntimeError(
            "this song asks for the owner's voice, but voice conversion is off on this server "
            "(VOICE_PROVIDER=off)"
        )
    store = ctx.store
    # A missing voice model is the owner's to fix, not a reason to quietly use the AI vocal.
    try:
        model = await store.load_audio(setup.model_asset_id) if setup.model_asset_id else None
        target = await store.load_audio(setup.target_asset_id) if setup.target_asset_id else None
    except Exception as exc:
        raise RuntimeError(
            "the voice model or the voice clip of this song's voice profile is missing: "
            "register the voice again (scripts/voice.py register)"
        ) from exc
    try:
        sep = await voice.separate_vocals(audio)
        conv = await voice.convert(
            sep.vocals,
            converter=setup.converter,
            settings=setup.settings,
            model=model,
            target=target,
        )
        remixed, cleanup = await asyncio.to_thread(
            vocal_fx.finish_wav, conv.audio, sep.vocals, sep.instrumental, audio
        )
    except Exception as exc:
        why = short_reason(exc)
        log.warning("voice.failed_kept_take", error_type=type(exc).__name__, why=why)
        return VoiceStep(None, None, f"the voice conversion failed ({why})")
    meta = {"separator": sep.separator, "converter": setup.converter}

    async def keep(name: str, data: bytes) -> Any:
        return await store.save_audio(
            kind=AssetKind.VOICE_STEM,
            data=data,
            # As it came from the GPU: stored unchanged, so its spool copy is released (D-060).
            content_type="audio/flac" if data[:4] == b"fLaC" else "audio/wav",
            source_asset_id=candidate.audio_asset_id,
            stem_name=name,
            meta=meta,
        )

    # A test converter (the mock, or a pod running the stub backend) returns the vocal unchanged:
    # the song must not claim the owner's voice (review, work order 2).
    test_run = bool(conv.report.get("mock") or conv.report.get("stub"))
    record = VoiceRecord(
        voice_profile_id=profile_id,
        converter=f"{setup.converter} (test converter)" if test_run else setup.converter,
        disclosure=TEST_DISCLOSURE if test_run else VOICE_DISCLOSURE,
        separator=sep.separator,
        settings=setup.settings,
        model_asset_id=setup.model_asset_id,
        target_asset_id=setup.target_asset_id,
        original_vocal_asset_id=await keep("lead_vocal", sep.vocals),
        instrumental_asset_id=await keep("instrumental", sep.instrumental),
        converted_vocal_asset_id=await keep("converted_vocal", conv.audio),
        converter_report=conv.report,
        cleanup=cleanup,
    )
    if problems := cleanup.get("problems"):
        log.warning("voice.checks_failed_kept_take", problems=problems)
        return VoiceStep(
            None, record, "the converted vocal failed the checks: " + "; ".join(problems)
        )
    return VoiceStep(remixed, record)


def _disclosed(data: bytes, disclosure: str | None) -> bytes:
    return vocal_fx.tag_wav(data, disclosure) if disclosure else data


async def run(state: PipelineState, ctx: PipelineContext) -> StageResult:
    p, store = ctx.providers, ctx.store
    selected_index = state["selection"].selected_index
    candidate = next(c for c in state["generation"].candidates if c.index == selected_index)

    audio = await store.load_audio(candidate.audio_asset_id)
    step = await _in_owners_voice(state, ctx, candidate, audio)
    voiced = step is not None and step.audio is not None
    disclosure = step.record.disclosure if voiced and step and step.record else None
    if step is not None and step.audio is not None:
        audio = step.audio  # the bus mix, stems and measurements all work on the remix
    # Stems for the Studio and stem export, separated once from the chosen take.
    stems = await p.separator.separate(audio)
    stem_ids = {
        name: await store.save_audio(
            kind=AssetKind.STEM,
            data=await asyncio.to_thread(_disclosed, data, disclosure),
            content_type="audio/wav",
            source_asset_id=candidate.audio_asset_id,
            stem_name=name,
            # Which separator made it: the Studio labels mock stems (copies of the mix) as such.
            meta={"separator": getattr(p.separator, "NAME", "unknown")},
        )
        for name, data in stems.items()
    }
    features = await p.analyzer.analyze(audio)

    prompt = "".join(
        [
            block("Creative brief", state["direction"]),
            block("Blueprint", state["blueprint"]),
            block("Take measurements", _measurements(features)),
            block("Revision requested by the user", state["input"].instruction),
        ]
    )
    result = await p.llm.structured(system=SYSTEM, prompt=prompt, schema=MixPlan, task="mixing")
    plan = result.value.model_copy(update={"stems": []})
    mixed = await p.processor.mix_bus(audio, bus_settings(plan))
    mix_id = await store.save_audio(
        kind=AssetKind.MIX,
        data=await asyncio.to_thread(_disclosed, mixed, disclosure),
        content_type="audio/wav",
        duration_s=candidate.duration_s,
        source_asset_id=candidate.audio_asset_id,
        meta={
            "plan": plan.model_dump(mode="json"),
            **({"disclosure": disclosure} if disclosure else {}),
        },
    )
    out = MixOutput(
        plan=plan,
        mix_asset_id=mix_id,
        stem_asset_ids=stem_ids,
        voice=step.record if step is not None and voiced else None,
        voice_failed=step.failed if step is not None else None,
        voice_rejected=step.record if step is not None and not voiced else None,
    )
    return StageResult(out, usage=[result.usage])


node = stage_node(Stage.MIXING, run)
