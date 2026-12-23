"""Stage 8 with the owner's voice (D-162): separate -> convert -> clean up and remix -> bus mix.
Mock providers and a fake GPU client only; no GPU, no real voice."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from typing import Any

import pytest
import soundfile as sf

from omu.db.models.enums import AssetKind, Stage
from omu.pipeline.graph import run_pipeline
from omu.pipeline.nodes._common import StageFailed
from omu.pipeline.schemas import TEST_DISCLOSURE, VOICE_DISCLOSURE, GenerationInput
from omu.pipeline.store import InMemoryPipelineStore, VoiceSetup
from omu.providers.audio_utils import scale_wav, synth_wav
from omu.providers.gpu import JobResult
from omu.providers.voice import GpuVoiceConverter, MockVoiceConverter
from tests.unit.test_pipeline import INPUT, make_ctx, store_of


def model_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("model.pth", b"w")
        z.writestr("model.index", b"i")
    return buf.getvalue()


class Converter(MockVoiceConverter):
    """Like a real converter's report (the mock's says "mock": a test run)."""

    async def convert(self, vocal: bytes, **kw: Any) -> Any:
        out = await super().convert(vocal, **kw)
        return type(out)(out.audio, {k: v for k, v in out.report.items() if k != "mock"})


def voiced_ctx(converter: str = "applio", *, provider: bool = True) -> tuple[Any, uuid.UUID]:
    store = InMemoryPipelineStore(storage=None)  # type: ignore[arg-type]
    ctx = make_ctx(store)
    profile = uuid.uuid4()
    model = store.add_upload(AssetKind.VOICE_MODEL, model_zip()) if converter == "applio" else None
    target = (
        store.add_upload(AssetKind.VOICE_CLIP, synth_wav(1, 1.0)) if converter != "applio" else None
    )
    store.voice_setups[profile] = VoiceSetup(
        converter=converter, settings={"pitch": 0}, model_asset_id=model, target_asset_id=target
    )
    if provider:
        ctx.providers.voice = Converter()
    return ctx, profile


def with_voice(profile: uuid.UUID) -> GenerationInput:
    return INPUT.model_copy(update={"voice_profile_id": profile})


async def test_the_mix_is_sung_in_the_owners_voice_and_says_so() -> None:
    ctx, profile = voiced_ctx()
    final = await run_pipeline(ctx, with_voice(profile))
    voice = final["mixing"].voice
    assert voice is not None
    assert voice.converter == "applio" and voice.separator == "mock"
    assert voice.disclosure == VOICE_DISCLOSURE
    assert VOICE_DISCLOSURE == "Vocals: AI-converted to the owner's own voice. Music: AI-generated."
    assert {"offset_ms", "gain_db", "eq"} <= set(voice.cleanup)
    store = store_of(ctx)
    stems = {a["stem_name"] for a in store.assets.values() if a["kind"] is AssetKind.VOICE_STEM}
    assert stems == {"lead_vocal", "instrumental", "converted_vocal"}
    for asset_id in (voice.original_vocal_asset_id, voice.converted_vocal_asset_id,
                     voice.instrumental_asset_id):  # fmt: skip
        assert store.assets[asset_id]["kind"] is AssetKind.VOICE_STEM
    saved = store.stages[Stage.MIXING].output
    assert saved is not None and saved["voice"]["converter"] == "applio"  # persisted with the stage


async def test_zero_shot_converters_use_the_owners_clip() -> None:
    ctx, profile = voiced_ctx("seedvc")
    final = await run_pipeline(ctx, with_voice(profile))
    assert final["mixing"].voice is not None
    assert ctx.providers.voice.calls[-1]["roles"] == ["target", "vocal"]


async def test_a_profile_without_conversion_leaves_the_mix_alone() -> None:
    ctx = make_ctx()
    final = await run_pipeline(ctx, INPUT)
    assert final["mixing"].voice is None


async def test_voice_conversion_switched_off_fails_clearly_instead_of_skipping() -> None:
    ctx, profile = voiced_ctx(provider=False)
    with pytest.raises(StageFailed, match="voice"):
        await run_pipeline(ctx, with_voice(profile))


class FailingConverter(Converter):
    """The pod's tool failed; its message names a file on the pod."""

    async def convert(self, vocal: bytes, **kw: Any) -> Any:
        raise RuntimeError(
            "applio failed: /workspace/voice/omu_1234/model.pth missing" + chr(10) + "Trace..."
        )


class SilentConverter(Converter):
    async def convert(self, vocal: bytes, **kw: Any) -> Any:
        out = await super().convert(vocal, **kw)
        return type(out)(scale_wav(vocal, 0.0), out.report)


def comment_of(data: bytes) -> str:
    with sf.SoundFile(io.BytesIO(data)) as f:
        return str(f.comment or "")


async def test_a_failed_conversion_keeps_the_original_take_and_says_why() -> None:
    ctx, profile = voiced_ctx()
    ctx.providers.voice = FailingConverter()
    final = await run_pipeline(ctx, with_voice(profile))
    mix = final["mixing"]
    assert mix.voice is None  # no disclosure: the song has the AI vocal
    assert mix.voice_failed is not None and "voice conversion failed" in mix.voice_failed
    assert "/workspace" not in mix.voice_failed and "model.pth" not in mix.voice_failed
    assert final["mastering"] is not None  # the song still finishes
    store = store_of(ctx)
    assert VOICE_DISCLOSURE not in comment_of(await store.load_audio(mix.mix_asset_id))


async def test_a_conversion_that_fails_the_checks_keeps_the_take() -> None:
    ctx, profile = voiced_ctx()
    ctx.providers.voice = SilentConverter()
    final = await run_pipeline(ctx, with_voice(profile))
    mix = final["mixing"]
    assert mix.voice is None and mix.voice_failed is not None and "silent" in mix.voice_failed
    rejected = mix.voice_rejected
    assert rejected is not None and rejected.cleanup["problems"]  # kept to be checked
    store = store_of(ctx)
    assert store.assets[rejected.converted_vocal_asset_id]["kind"] is AssetKind.VOICE_STEM


async def test_a_missing_voice_model_fails_the_song_clearly() -> None:
    ctx, profile = voiced_ctx()
    setup = store_of(ctx).voice_setups[profile]
    store_of(ctx).voice_setups[profile] = setup.__class__(
        converter="applio", settings={}, model_asset_id=uuid.uuid4(), target_asset_id=None
    )
    with pytest.raises(StageFailed):
        await run_pipeline(ctx, with_voice(profile))


async def test_files_in_the_owners_voice_carry_the_disclosure() -> None:
    ctx, profile = voiced_ctx()
    final = await run_pipeline(ctx, with_voice(profile))
    store = store_of(ctx)
    mix, master = final["mixing"], final["mastering"]
    assert comment_of(await store.load_audio(mix.mix_asset_id)) == VOICE_DISCLOSURE
    assert comment_of(await store.load_audio(master.master_asset_id)) == VOICE_DISCLOSURE
    for stem_id in mix.stem_asset_ids.values():
        assert comment_of(await store.load_audio(stem_id)) == VOICE_DISCLOSURE


async def test_a_test_converter_never_claims_the_owners_voice() -> None:
    ctx, profile = voiced_ctx()
    ctx.providers.voice = MockVoiceConverter()  # its report says "mock": the vocal is unchanged
    final = await run_pipeline(ctx, with_voice(profile))
    voice = final["mixing"].voice
    assert voice is not None and voice.disclosure == TEST_DISCLOSURE
    assert "test converter" in voice.converter
    master = await store_of(ctx).load_audio(final["mastering"].master_asset_id)
    assert comment_of(master) == TEST_DISCLOSURE


async def test_files_with_the_ai_vocal_carry_no_voice_disclosure() -> None:
    ctx = make_ctx()
    final = await run_pipeline(ctx, INPUT)
    store = store_of(ctx)
    assert comment_of(await store.load_audio(final["mastering"].master_asset_id)) == ""


# --- the GPU provider against a fake client --------------------------------------------------


class FakeClient:
    def __init__(self, outputs: dict[str, bytes]) -> None:
        self.outputs = outputs
        self.calls: list[dict[str, Any]] = []

    async def run(
        self, kind: str, params: dict[str, Any], inputs: dict[str, bytes], key: str,
        timeout_s: float | None = None,
    ) -> JobResult:  # fmt: skip
        self.calls.append({"kind": kind, "params": params, "roles": sorted(inputs),
                           "key": key, "timeout_s": timeout_s})  # fmt: skip
        return JobResult("j1", 1.0, self.outputs)


async def test_gpu_separate_vocals_reads_both_stems_and_the_report() -> None:
    wav = synth_wav(2, 0.5)
    report = json.dumps({"separator": "demucs"}).encode()
    client = FakeClient({"vocals.flac": wav, "instrumental.flac": wav, "separation.json": report})
    out = await GpuVoiceConverter(client).separate_vocals(wav)  # type: ignore[arg-type]
    assert out.vocals == wav and out.instrumental == wav and out.separator == "demucs"
    assert client.calls[0]["kind"] == "separate_vocals"


async def test_gpu_convert_sends_the_model_with_each_job() -> None:
    wav = synth_wav(2, 0.5)
    client = FakeClient({"converted.flac": wav, "voice.json": b'{"converter": "applio"}'})
    conv = GpuVoiceConverter(client)  # type: ignore[arg-type]
    out = await conv.convert(wav, converter="applio", settings={"pitch": 2}, model=model_zip())
    call = client.calls[0]
    assert call["kind"] == "convert_voice" and call["roles"] == ["model", "vocal"]
    assert call["params"] == {"converter": "applio", "pitch": 2}
    assert out.audio == wav and out.report["converter"] == "applio"


async def test_gpu_training_gets_its_own_long_timeout() -> None:
    client = FakeClient({"voice_model.zip": model_zip(), "train.json": b'{"saved": "x.pth"}'})
    conv = GpuVoiceConverter(client)  # type: ignore[arg-type]
    out = await conv.train(model_zip(), trainer="applio", settings={"max_minutes": 90})
    assert client.calls[0]["kind"] == "train_voice"
    assert client.calls[0]["timeout_s"] == 90 * 60 + 15 * 60  # the pod's cap plus a margin
    assert out.model == model_zip() and out.report["saved"] == "x.pth"
