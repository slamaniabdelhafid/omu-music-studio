"""Builds the provider set from settings. Real backends that aren't built yet fail loudly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from omu.config import Settings
from omu.providers.audio import (
    AudioAnalyzer,
    AudioProcessor,
    MockAudioAnalyzer,
    MockAudioProcessor,
    MockStemSeparator,
    MockTranscriber,
    StemSeparator,
    Transcriber,
)
from omu.providers.gpu import (
    AceStepMusicGenerator,
    GpuClient,
    GpuStemSeparator,
    GpuTranscriber,
)
from omu.providers.lazy import Lazy
from omu.providers.llm import AnthropicCompatibleLLM, LLMProvider, MockLLM
from omu.providers.memory import (
    Embedder,
    InMemoryStyleMemory,
    LocalEmbedder,
    MockEmbedder,
    QdrantStyleMemory,
    StyleMemory,
    VoyageEmbedder,
    collection_name,
)
from omu.providers.music import MockMusicGenerator, MusicGenerator
from omu.providers.storage import LocalFileStorage, ObjectStorage
from omu.providers.voice import GpuVoiceConverter, MockVoiceConverter, VoiceConverter


@dataclass
class Providers:
    llm: LLMProvider
    music: MusicGenerator
    storage: ObjectStorage
    separator: StemSeparator
    transcriber: Transcriber
    analyzer: AudioAnalyzer
    processor: AudioProcessor
    embedder: Embedder
    memory: StyleMemory
    voice: VoiceConverter | None = None  # VOICE_PROVIDER=off: None (D-162)


class ProviderNotAvailable(RuntimeError):
    pass


def _not_built(kind: str, value: str) -> ProviderNotAvailable:
    return ProviderNotAvailable(
        f"{kind} provider {value!r} is not implemented yet (ROADMAP Phase 4). "
        f"Set {kind.upper()}_PROVIDER=mock for development."
    )


def _build_llm(settings: Settings, mock_responders: dict[Any, Any]) -> LLMProvider:
    if settings.llm_provider == "mock":
        return MockLLM(mock_responders)
    return AnthropicCompatibleLLM(
        api_key=settings.anthropic_api_key.get_secret_value(),
        base_url=settings.anthropic_base_url,
        model=settings.llm_model,
        timeout_s=settings.llm_timeout_s,
    )


def _gpu_client(settings: Settings) -> GpuClient | None:
    """One client per process, shared by generation, separation and transcription, so its
    in-flight limit covers all of them."""
    if (
        settings.music_provider == "mock"
        and settings.separation_provider == "mock"
        and settings.stt_provider == "mock"
        and settings.voice_provider != "gpu"
    ):
        return None
    return GpuClient(
        settings.ace_step_base_url,
        settings.ace_step_api_key.get_secret_value(),
        max_in_flight=settings.gpu_max_in_flight,
        poll_s=settings.gpu_poll_s,
        job_timeout_s=settings.gpu_job_timeout_s,
        spool_dir=settings.gpu_spool_dir,
    )


def _build_embedder(settings: Settings) -> Embedder:
    match settings.embeddings_provider:
        case "local":
            return LocalEmbedder(
                settings.local_embedding_model, cache_dir=str(settings.embedding_cache_dir)
            )
        case "voyage":
            return VoyageEmbedder(settings.voyage_api_key.get_secret_value(), settings.voyage_model)
        case _:
            return MockEmbedder()


def _embedder_id(embedder: Embedder) -> str:
    return str(getattr(embedder, "model_name", None) or getattr(embedder, "model", "mock"))


def _build_memory(settings: Settings, embedder: Embedder) -> StyleMemory:
    if settings.vector_provider != "qdrant":
        return InMemoryStyleMemory()
    name = collection_name(
        settings.qdrant_collection_prefix, _embedder_id(embedder), embedder.dimension
    )
    # Built on first use: only the worker searches the memory, the API never does (D-061).
    return cast(
        StyleMemory,
        Lazy(
            "qdrant style memory",
            lambda: QdrantStyleMemory(settings.qdrant_url, name, embedder.dimension),
        ),
    )


def build_providers(settings: Settings) -> Providers:
    from omu.pipeline.mock_responses import MOCK_RESPONDERS  # pipeline-specific canned data

    gpu = _gpu_client(settings)
    music: MusicGenerator = MockMusicGenerator()
    separator: StemSeparator = MockStemSeparator()
    transcriber: Transcriber = MockTranscriber()
    if gpu is not None:
        if settings.music_provider == "ace_step":
            music = AceStepMusicGenerator(
                gpu,
                dit_model=settings.acestep_dit_model,
                use_lm=settings.acestep_use_lm,
                cot_caption=settings.acestep_cot_caption,
                cot_language=settings.acestep_cot_language,
                send_time_signature=settings.acestep_send_time_signature,
                strip_arabic_diacritics=settings.acestep_strip_arabic_diacritics,
            )
        if settings.separation_provider == "demucs":
            separator = GpuStemSeparator(gpu)
        if settings.stt_provider == "faster_whisper":
            transcriber = GpuTranscriber(gpu)

    analyzer: AudioAnalyzer = MockAudioAnalyzer()
    processor: AudioProcessor = MockAudioProcessor()
    if settings.audio_dsp_provider == "native":
        # Built on first use, so scipy/pedalboard/librosa load only in the worker, and only
        # once audio is actually analysed or processed (D-061).
        def native_analyzer() -> AudioAnalyzer:
            from omu.providers.dsp import NativeAudioAnalyzer

            return NativeAudioAnalyzer()

        def native_processor() -> AudioProcessor:
            from omu.providers.dsp import NativeAudioProcessor

            return NativeAudioProcessor()

        analyzer = cast(AudioAnalyzer, Lazy("native audio analyzer", native_analyzer))
        processor = cast(AudioProcessor, Lazy("native audio processor", native_processor))
    embedder = _build_embedder(settings)
    voice: VoiceConverter | None = None
    if settings.voice_provider == "mock":
        voice = MockVoiceConverter()
    elif settings.voice_provider == "gpu" and gpu is not None:
        voice = GpuVoiceConverter(gpu)

    return Providers(
        llm=_build_llm(settings, MOCK_RESPONDERS),
        music=music,
        storage=LocalFileStorage(  # "mock" and "local" are both files on this machine
            settings.local_storage_dir,
            settings.app_secret_key.get_secret_value(),
            settings.api_public_url,
            min_free_bytes=int(settings.local_storage_min_free_gb * 1024**3),
        ),
        separator=separator,
        transcriber=transcriber,
        analyzer=analyzer,
        processor=processor,
        embedder=embedder,
        memory=_build_memory(settings, embedder),
        voice=voice,
    )
