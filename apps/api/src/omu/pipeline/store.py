"""Persistence boundary for the pipeline.

Agents never touch the ORM or object storage directly — they go through `PipelineStore`,
which is scoped to exactly one generation (and therefore one workspace). The DB-backed
implementation lives in `omu.pipeline.db_store`; `InMemoryPipelineStore` backs unit tests.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel

from omu.db.models.enums import AssetKind, Stage, StageStatus
from omu.pipeline.schemas import CandidateScore
from omu.providers.llm import LLMUsage
from omu.providers.storage import ObjectStorage


class AssetNotFound(LookupError):
    """Asset missing or owned by another workspace (indistinguishable on purpose)."""


@dataclass(frozen=True)
class StageRecord:
    stage: Stage
    status: StageStatus
    output: dict[str, Any] | None
    usage: list[LLMUsage]
    duration_ms: int


class PipelineStore(Protocol):
    generation_id: uuid.UUID
    workspace_id: uuid.UUID

    async def stage_started(self, stage: Stage) -> None: ...

    async def save_stage(
        self,
        stage: Stage,
        status: StageStatus,
        output: BaseModel | None,
        usage: list[LLMUsage],
        duration_ms: int,
    ) -> None: ...

    async def save_audio(
        self,
        *,
        kind: AssetKind,
        data: bytes,
        content_type: str,
        duration_s: float | None = None,
        source_asset_id: uuid.UUID | None = None,
        stem_name: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> uuid.UUID: ...

    async def load_audio(self, asset_id: uuid.UUID) -> bytes: ...

    async def audio_available(self, asset_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Which of these assets can still be loaded (the owner may have removed some)."""
        ...

    async def create_candidate(
        self,
        *,
        index: int,
        seed: int,
        audio_asset_id: uuid.UUID,
        duration_s: float,
        provider_meta: dict[str, Any],
    ) -> uuid.UUID: ...

    async def save_scores(self, scores: dict[uuid.UUID, CandidateScore]) -> None: ...

    async def voice_lora_key(self, voice_profile_id: uuid.UUID) -> str | None: ...

    async def voice_setup(self, voice_profile_id: uuid.UUID) -> VoiceSetup | None:
        """The profile's conversion setup (D-162). None for a profile not set up for conversion;
        an error for a missing or not-ready one (the song asked for the owner's voice)."""
        ...


@dataclass(frozen=True)
class VoiceSetup:
    converter: str  # applio | seedvc | yingmusic
    settings: dict[str, Any]
    model_asset_id: uuid.UUID | None  # a voice_model zip (Applio, or a fine-tuned Seed-VC)
    target_asset_id: uuid.UUID | None  # a clip of the owner's voice (zero-shot converters)


@dataclass
class InMemoryPipelineStore:
    """Test double that mirrors the DB store's semantics, including workspace scoping."""

    storage: ObjectStorage
    generation_id: uuid.UUID = field(default_factory=uuid.uuid4)
    workspace_id: uuid.UUID = field(default_factory=uuid.uuid4)
    stages: dict[Stage, StageRecord] = field(default_factory=dict)
    started: list[Stage] = field(default_factory=list)
    assets: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    candidates: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    voice_loras: dict[uuid.UUID, str] = field(default_factory=dict)
    voice_setups: dict[uuid.UUID, VoiceSetup] = field(default_factory=dict)

    async def stage_started(self, stage: Stage) -> None:
        self.started.append(stage)

    async def save_stage(
        self,
        stage: Stage,
        status: StageStatus,
        output: BaseModel | None,
        usage: list[LLMUsage],
        duration_ms: int,
    ) -> None:
        dumped = output.model_dump(mode="json") if output is not None else None
        self.stages[stage] = StageRecord(stage, status, dumped, usage, duration_ms)

    async def save_audio(
        self,
        *,
        kind: AssetKind,
        data: bytes,
        content_type: str,
        duration_s: float | None = None,
        source_asset_id: uuid.UUID | None = None,
        stem_name: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> uuid.UUID:
        asset_id = uuid.uuid4()
        key = f"ws/{self.workspace_id}/{kind.value}/{asset_id}.wav"
        await self.storage.put(key, data, content_type)
        self.assets[asset_id] = {
            "workspace_id": self.workspace_id,
            "kind": kind,
            "key": key,
            "source_asset_id": source_asset_id,
            "stem_name": stem_name,
            "duration_s": duration_s,
        }
        return asset_id

    def add_upload(
        self, kind: AssetKind, data: bytes, workspace_id: uuid.UUID | None = None
    ) -> uuid.UUID:
        """Test helper: register a user upload (optionally in another workspace)."""
        asset_id = uuid.uuid4()
        key = f"uploads/{asset_id}.wav"
        self.storage.objects[key] = (data, "audio/wav")  # type: ignore[attr-defined]
        self.assets[asset_id] = {
            "workspace_id": workspace_id or self.workspace_id,
            "kind": kind,
            "key": key,
        }
        return asset_id

    async def load_audio(self, asset_id: uuid.UUID) -> bytes:
        asset = self.assets.get(asset_id)
        if asset is None or asset["workspace_id"] != self.workspace_id:
            raise AssetNotFound(str(asset_id))
        return await self.storage.get(asset["key"])

    async def audio_available(self, asset_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        return {
            a
            for a in asset_ids
            if a in self.assets and self.assets[a]["workspace_id"] == self.workspace_id
        }

    async def create_candidate(
        self,
        *,
        index: int,
        seed: int,
        audio_asset_id: uuid.UUID,
        duration_s: float,
        provider_meta: dict[str, Any],
    ) -> uuid.UUID:
        candidate_id = uuid.uuid4()
        self.candidates[candidate_id] = {
            "index": index,
            "seed": seed,
            "audio_asset_id": audio_asset_id,
            "duration_s": duration_s,
            "provider_meta": provider_meta,
        }
        return candidate_id

    async def save_scores(self, scores: dict[uuid.UUID, CandidateScore]) -> None:
        for candidate_id, score in scores.items():
            self.candidates[candidate_id]["scores"] = score.dimensions
            self.candidates[candidate_id]["overall_score"] = score.overall

    async def voice_lora_key(self, voice_profile_id: uuid.UUID) -> str | None:
        return self.voice_loras.get(voice_profile_id)

    async def voice_setup(self, voice_profile_id: uuid.UUID) -> VoiceSetup | None:
        return self.voice_setups.get(voice_profile_id)
