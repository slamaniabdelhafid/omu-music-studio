"""Chat and hand edits on a song's current version (OMU_CHANGES §4, D-077, D-078).

Workspace-scoped like every song service: a song that isn't yours is "not found". Mix edits
change the version's edit list at once (no GPU, no credits); a creative edit is only proposed
here, with the entry stage the regeneration router picked: the client confirms it through the
existing `POST /v1/songs/{id}/regenerate` with that `entry_stage`, which keeps the song's id
and history (D-012, D-029). Every message and reply is stored in the song's conversation.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.auth.principal import Principal
from omu.db.models import (
    Asset,
    EditSnapshot,
    Generation,
    MixState,
    Song,
    SongMessage,
    SongTrack,
    SongVersion,
)
from omu.db.models.enums import MessageRole, Stage
from omu.edits import engine
from omu.edits.ops import Track
from omu.edits.router import EditDecision, route_edit
from omu.pipeline.schemas import Blueprint, CreativeBrief
from omu.providers.llm import LLMProvider
from omu.services.llm_usage import record_llm_calls
from omu.services.songs import Conflict, InvalidInput, NotFound, _stage_outputs

MAX_MESSAGE_CHARS = 2000


@dataclass
class Target:
    song: Song
    version: SongVersion
    generation: Generation
    duration_s: float
    tracks: set[Track]


async def _target(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> Target:
    song = await s.scalar(
        select(Song).where(Song.id == song_id, Song.workspace_id == p.workspace_id)
    )
    if song is None:
        raise NotFound("song")
    if song.current_version_id is None:
        raise Conflict("song has no finished version to edit yet")
    version = await s.get(SongVersion, song.current_version_id)
    assert version is not None
    gen = await s.get(Generation, version.generation_id)
    assert gen is not None
    duration = None
    if version.master_asset_id is not None:
        duration = await s.scalar(
            select(Asset.duration_s).where(Asset.id == version.master_asset_id)
        )
    if not duration:
        blueprint = (await _stage_outputs(s, gen.id, [Stage.BLUEPRINT])).get(Stage.BLUEPRINT)
        duration = Blueprint.model_validate(blueprint).total_duration_s if blueprint else 0.0
    roles = await s.scalars(
        select(SongTrack.role).where(
            SongTrack.song_version_id == version.id, SongTrack.archived_at.is_(None)
        )
    )
    tracks = {Track.MIX} | {Track(r) for r in roles if r in Track._value2member_map_}
    return Target(song, version, gen, float(duration), tracks)


async def _mix_state(s: AsyncSession, p: Principal, version: SongVersion) -> MixState:
    row = await s.scalar(
        select(MixState).where(MixState.song_version_id == version.id).with_for_update()
    )
    if row is None:
        empty = engine.EditList()
        row = MixState(
            workspace_id=p.workspace_id,
            song_version_id=version.id,
            schema_version=empty.version,
            edit_list=empty.model_dump(mode="json"),
        )
        s.add(row)
        await s.flush()
    return row


def _load(row: MixState) -> engine.EditList:
    return engine.EditList.model_validate(row.edit_list)


def _save(row: MixState, state: engine.EditList) -> None:
    row.schema_version = state.version
    row.edit_list = state.model_dump(mode="json")  # a new object, so the change is tracked


def edits_stay_note(version_number: int, active_ops: int) -> str:
    """Edits belong to one version and never carry over to a new one (D-083): say so plainly
    wherever a new version is proposed."""
    if active_ops == 0:
        return (
            "A new version starts with no mix edits; edits stay with the version they were made on."
        )
    s = "" if active_ops == 1 else "s"
    return (
        f"Your {active_ops} mix edit{s} stay{'s' if active_ops == 1 else ''} on version "
        f"{version_number}; the new version starts without them."
    )


@dataclass
class EditsView:
    version_id: uuid.UUID
    version_number: int
    state: engine.EditList

    @property
    def can_undo(self) -> bool:
        return any(not b.undone for b in self.state.batches)

    @property
    def can_redo(self) -> bool:
        return any(b.undone for b in self.state.batches)


@dataclass
class ChatResult:
    decision: EditDecision
    user_message: SongMessage
    reply_message: SongMessage
    batch_id: uuid.UUID | None
    edits: EditsView


async def chat(
    s: AsyncSession, p: Principal, song_id: uuid.UUID, *, message: str, llm: LLMProvider
) -> ChatResult:
    text = message.strip()
    if not text:
        raise InvalidInput("the message is empty")
    if len(text) > MAX_MESSAGE_CHARS:
        raise InvalidInput(f"the message is longer than {MAX_MESSAGE_CHARS} characters")
    t = await _target(s, p, song_id)
    row = await _mix_state(s, p, t.version)
    state = _load(row)
    outputs = await _stage_outputs(s, t.generation.id, [Stage.DIRECTION, Stage.BLUEPRINT])
    started = time.monotonic()
    decision, usages = await route_edit(
        llm,
        message=text,
        brief=CreativeBrief.model_validate(outputs[Stage.DIRECTION]),
        blueprint=Blueprint.model_validate(outputs[Stage.BLUEPRINT]),
        song_duration_s=t.duration_s,
        tracks=t.tracks,
        existing_ops=state.op_count,
    )
    # The router's LLM cost counts toward spend like a pipeline stage's (D-083).
    record_llm_calls(
        s,
        workspace_id=p.workspace_id,
        song_id=t.song.id,
        task="edit_router",
        usages=usages,
        duration_ms=round((time.monotonic() - started) * 1000),
    )
    asked = SongMessage(song_id=t.song.id, role=MessageRole.USER, content=text)
    s.add(asked)
    await s.flush()
    batch_id = None
    if decision.validated.ops:
        state, batch = engine.apply(state, decision.validated.ops, message_id=asked.id)
        _save(row, state)
        batch_id = batch.id
    # Counted after this message's own mix part, which "both" applies to this version too.
    if decision.regeneration is not None:
        decision.reply += " " + edits_stay_note(t.version.version_number, state.op_count)
    record = {
        "batch_id": str(batch_id) if batch_id else None,
        "ops": [op.model_dump(mode="json") for op in decision.validated.ops],
        "clamped": decision.validated.clamped,
        "rejected": decision.validated.rejected,
        "regeneration": (
            decision.regeneration.model_dump(mode="json") if decision.regeneration else None
        ),
        "needs_gpu": decision.needs_gpu,
        "edits_carry_over": False,  # D-083
    }
    reply = SongMessage(
        song_id=t.song.id,
        role=MessageRole.ASSISTANT,
        content=decision.reply,
        kind=decision.kind,
        edit_batch=record,
    )
    s.add(reply)
    await s.commit()
    return ChatResult(
        decision, asked, reply, batch_id, EditsView(t.version.id, t.version.version_number, state)
    )


async def view(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> EditsView:
    t = await _target(s, p, song_id)
    row = await s.scalar(select(MixState).where(MixState.song_version_id == t.version.id))
    return EditsView(
        t.version.id, t.version.version_number, _load(row) if row else engine.EditList()
    )


async def step(s: AsyncSession, p: Principal, song_id: uuid.UUID, *, back: bool) -> EditsView:
    """Undo (back=True) or redo the latest batch."""
    t = await _target(s, p, song_id)
    row = await _mix_state(s, p, t.version)
    try:
        state, _batch = (engine.undo if back else engine.redo)(_load(row))
    except engine.NothingTo as exc:
        raise Conflict(str(exc)) from exc
    _save(row, state)
    await s.commit()
    return EditsView(t.version.id, t.version.version_number, state)


async def snapshot(s: AsyncSession, p: Principal, song_id: uuid.UUID, *, name: str) -> EditSnapshot:
    name = name.strip()
    if not 1 <= len(name) <= 80:
        raise InvalidInput("a snapshot name needs 1 to 80 characters")
    t = await _target(s, p, song_id)
    current = await s.scalar(select(MixState).where(MixState.song_version_id == t.version.id))
    state = _load(current) if current else engine.EditList()
    snap = EditSnapshot(
        workspace_id=p.workspace_id,
        song_version_id=t.version.id,
        name=name,
        edit_list=state.model_dump(mode="json"),
    )
    s.add(snap)
    await s.commit()
    return snap


async def snapshots(s: AsyncSession, p: Principal, song_id: uuid.UUID) -> list[EditSnapshot]:
    t = await _target(s, p, song_id)
    rows = await s.scalars(
        select(EditSnapshot)
        .where(EditSnapshot.song_version_id == t.version.id)
        .order_by(EditSnapshot.created_at)
    )
    return list(rows)


async def restore(
    s: AsyncSession, p: Principal, song_id: uuid.UUID, snapshot_id: uuid.UUID
) -> EditsView:
    """Make a snapshot's edit list current. The list it replaces is kept as a snapshot first,
    so a restore loses nothing."""
    t = await _target(s, p, song_id)
    snap = await s.scalar(
        select(EditSnapshot).where(
            EditSnapshot.id == snapshot_id,
            EditSnapshot.song_version_id == t.version.id,
            EditSnapshot.workspace_id == p.workspace_id,
        )
    )
    if snap is None:
        raise NotFound("snapshot")
    row = await _mix_state(s, p, t.version)
    s.add(
        EditSnapshot(
            workspace_id=p.workspace_id,
            song_version_id=t.version.id,
            name=f"before restoring {snap.name}"[:80],
            edit_list=row.edit_list,
        )
    )
    state = engine.EditList.model_validate(snap.edit_list)
    _save(row, state)
    await s.commit()
    return EditsView(t.version.id, t.version.version_number, state)
