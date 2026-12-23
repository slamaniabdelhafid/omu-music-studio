"""Postgres + object-storage implementation of PipelineStore, scoped to one generation.

Each operation uses its own short session and commits immediately, so stage progress and
outputs are visible to the API (and survive a worker crash) while the run is in flight.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from omu.audio_codec import FLAC, MP3, mp3_preview, probe, to_flac, to_wav
from omu.audio_formats import extension_for
from omu.db.models import Asset, Candidate, Generation, StageOutput, VoiceProfile
from omu.db.models.enums import AssetKind, AssetStatus, Stage, StageStatus, VoiceProfileStatus
from omu.pipeline.schemas import CandidateScore
from omu.pipeline.store import AssetNotFound, VoiceSetup
from omu.providers.llm import LLMUsage
from omu.providers.storage import LocalFileStorage, ObjectStorage
from omu.services import spool

# Generated audio is stored as FLAC (D-053); takes, mixes and masters also get an MP3 preview.
FLAC_KINDS = frozenset(
    {
        AssetKind.CANDIDATE_AUDIO,
        AssetKind.STEM,
        AssetKind.MIX,
        AssetKind.MASTER,
        AssetKind.VOICE_STEM,
    }
)
PREVIEW_KINDS = frozenset(
    {AssetKind.CANDIDATE_AUDIO, AssetKind.MIX, AssetKind.MASTER, AssetKind.VOICE_STEM}
)


def storage_key(
    workspace_id: uuid.UUID, kind: AssetKind, asset_id: uuid.UUID, content_type: str
) -> str:
    return f"ws/{workspace_id}/{kind.value}/{asset_id}{extension_for(content_type)}"


class DbPipelineStore:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        storage: ObjectStorage,
        *,
        generation_id: uuid.UUID,
        workspace_id: uuid.UUID,
        parent_generation_id: uuid.UUID | None = None,
    ) -> None:
        self._sm = sessionmaker
        self._storage = storage
        self.generation_id = generation_id
        self.workspace_id = workspace_id
        self._parent_id = parent_generation_id

    async def stage_started(self, stage: Stage) -> None:
        async with self._sm() as s, s.begin():
            await s.execute(
                update(Generation)
                .where(Generation.id == self.generation_id)
                .values(current_stage=stage)
            )

    async def save_stage(
        self,
        stage: Stage,
        status: StageStatus,
        output: BaseModel | None,
        usage: list[LLMUsage],
        duration_ms: int,
    ) -> None:
        async with self._sm() as s, s.begin():
            inherited_from = None
            if status is StageStatus.INHERITED and self._parent_id is not None:
                inherited_from = await s.scalar(
                    select(StageOutput.id).where(
                        StageOutput.generation_id == self._parent_id, StageOutput.stage == stage
                    )
                )
            values: dict[str, Any] = {
                "status": status,
                "output": output.model_dump(mode="json") if output is not None else {},
                "inherited_from_id": inherited_from,
                "provider": usage[0].provider if usage else None,
                "model": usage[0].model if usage else None,
                "input_tokens": sum(u.input_tokens for u in usage) if usage else None,
                "output_tokens": sum(u.output_tokens for u in usage) if usage else None,
                "cost_usd": _cost(usage),
                "duration_ms": duration_ms,
            }
            # Upsert: a retried run overwrites the stage's previous (failed) attempt.
            await s.execute(
                insert(StageOutput)
                .values(id=uuid.uuid4(), generation_id=self.generation_id, stage=stage, **values)
                .on_conflict_do_update(index_elements=["generation_id", "stage"], set_=values)
            )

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
        if kind in FLAC_KINDS and content_type != FLAC:
            data = await asyncio.to_thread(to_flac, data)
            content_type = FLAC
        info = await asyncio.to_thread(probe, data)
        if duration_s is None and info is not None:
            duration_s = info.duration_s
        asset_id = await self._store(
            kind, data, content_type, duration_s, source_asset_id, stem_name, meta or {}
        )
        if kind in PREVIEW_KINDS:
            preview = await asyncio.to_thread(mp3_preview, data)
            await self._store(AssetKind.PREVIEW, preview, MP3, duration_s, asset_id, None, {})
        return asset_id

    async def _store(
        self,
        kind: AssetKind,
        data: bytes,
        content_type: str,
        duration_s: float | None,
        source_asset_id: uuid.UUID | None,
        stem_name: str | None,
        meta: dict[str, Any],
    ) -> uuid.UUID:
        asset_id = uuid.uuid4()
        key = storage_key(self.workspace_id, kind, asset_id, content_type)
        await self._storage.put(key, data, content_type)
        digest = hashlib.sha256(data).hexdigest()
        if isinstance(self._storage, LocalFileStorage):
            # A GPU download now stored: its spool copy may go, but only if the stored file
            # re-hashed from disk equals the spool copy (D-060 item 15). Otherwise it stays.
            await asyncio.to_thread(spool.release_if_stored, self._storage.path_of(key), digest)
        async with self._sm() as s, s.begin():
            s.add(
                Asset(
                    id=asset_id,
                    workspace_id=self.workspace_id,
                    kind=kind,
                    status=AssetStatus.READY,
                    storage_key=key,
                    content_type=content_type,
                    size_bytes=len(data),
                    sha256=digest,
                    duration_s=duration_s,
                    source_asset_id=source_asset_id,
                    generation_id=self.generation_id,
                    stem_name=stem_name,
                    meta=meta,
                )
            )
        return asset_id

    async def load_audio(self, asset_id: uuid.UUID) -> bytes:
        async with self._sm() as s:
            key = await s.scalar(
                select(Asset.storage_key).where(
                    Asset.id == asset_id,
                    Asset.workspace_id == self.workspace_id,
                    Asset.status == AssetStatus.READY,
                )
            )
        if key is None:
            raise AssetNotFound(str(asset_id))
        data = await self._storage.get(key)
        # The pipeline works on WAV in memory; FLAC is only the storage format (D-053).
        return await asyncio.to_thread(to_wav, data) if data[:4] == b"fLaC" else data

    async def audio_available(self, asset_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        if not asset_ids:
            return set()
        async with self._sm() as s:
            found = await s.scalars(
                select(Asset.id).where(
                    Asset.id.in_(asset_ids),
                    Asset.workspace_id == self.workspace_id,
                    Asset.status == AssetStatus.READY,
                )
            )
            return set(found)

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
        async with self._sm() as s, s.begin():
            s.add(
                Candidate(
                    id=candidate_id,
                    generation_id=self.generation_id,
                    index=index,
                    seed=seed,
                    audio_asset_id=audio_asset_id,
                    duration_s=duration_s,
                    provider_meta=provider_meta,
                )
            )
        return candidate_id

    async def save_scores(self, scores: dict[uuid.UUID, CandidateScore]) -> None:
        async with self._sm() as s, s.begin():
            for candidate_id, score in scores.items():
                await s.execute(
                    update(Candidate)
                    .where(Candidate.id == candidate_id)
                    .values(
                        scores=score.dimensions,
                        overall_score=score.overall,
                        critique=score.critique,
                    )
                )

    async def voice_lora_key(self, voice_profile_id: uuid.UUID) -> str | None:
        async with self._sm() as s:
            return await s.scalar(
                select(Asset.storage_key)
                .join(VoiceProfile, VoiceProfile.lora_asset_id == Asset.id)
                .where(
                    VoiceProfile.id == voice_profile_id,
                    VoiceProfile.workspace_id == self.workspace_id,
                    VoiceProfile.status == VoiceProfileStatus.READY,
                )
            )

    async def voice_setup(self, voice_profile_id: uuid.UUID) -> VoiceSetup | None:
        async with self._sm() as s:
            profile = await s.scalar(
                select(VoiceProfile).where(
                    VoiceProfile.id == voice_profile_id,
                    VoiceProfile.workspace_id == self.workspace_id,
                )
            )
        # The song asked for the owner's voice: never mix it in the AI voice quietly.
        if profile is None:
            raise RuntimeError("the chosen voice profile doesn't exist in this workspace")
        if not profile.converter:
            return None  # a profile used another way (a LoRA): not a conversion
        if profile.status != VoiceProfileStatus.READY:
            raise RuntimeError(f"the voice profile {profile.name!r} is {profile.status}, not ready")
        return VoiceSetup(
            converter=profile.converter,
            settings=dict(profile.settings or {}),
            model_asset_id=profile.model_asset_id,
            target_asset_id=profile.target_asset_id,
        )


def _cost(usage: list[LLMUsage]) -> Decimal | None:
    """Summed LLM cost of a stage; None when nothing was priced (mock, or an unknown model)."""
    costs = [u.cost_usd for u in usage if u.cost_usd is not None]
    return Decimal(str(round(sum(costs), 8))) if costs else None
