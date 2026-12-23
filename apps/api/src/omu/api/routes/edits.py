"""Chat and hand edits on a song's current version (D-077, D-078). Mix edits apply at once;
a creative edit comes back as a proposal to confirm through `POST /v1/songs/{id}/regenerate`."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from omu.api.deps import PrincipalDep, ProvidersDep, SessionDep
from omu.db.models import EditSnapshot
from omu.db.models.enums import Stage
from omu.edits import engine
from omu.services import edits as svc
from omu.services import songs

router = APIRouter(prefix="/v1", tags=["edits"])


def _http(exc: Exception) -> HTTPException:
    match exc:
        case songs.NotFound():
            return HTTPException(status.HTTP_404_NOT_FOUND, f"{exc} not found")
        case songs.Conflict():
            return HTTPException(status.HTTP_409_CONFLICT, str(exc))
        case songs.InvalidInput():
            return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))
    raise exc


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=svc.MAX_MESSAGE_CHARS)


class RegenerationProposal(BaseModel):
    entry_stage: Stage
    rationale: str
    needs_gpu: bool
    # Edits never carry over to a new version (D-083): the new version starts with none, and
    # these stay on the current one.
    edits_carry_over: Literal[False] = False
    edits_left_behind: int = Field(description="Active mix edits that stay on the current version")


class BatchOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID | None
    ops: list[dict[str, Any]]
    undone: bool


class EditsOut(BaseModel):
    version_id: uuid.UUID
    version_number: int
    # Always false: an edit list belongs to one version; a new version starts empty (D-083).
    carries_over_to_new_versions: Literal[False] = False
    scope_note: str
    schema_version: int
    batches: list[BatchOut]
    effective: dict[str, engine.TrackSettings]
    can_undo: bool
    can_redo: bool


class ChatOut(BaseModel):
    kind: str  # mix_edit | creative_edit | both | clarify
    reply: str
    applied: list[dict[str, Any]]
    clamped: list[str]
    rejected: list[str]
    regeneration: RegenerationProposal | None
    question: str | None
    user_message_id: uuid.UUID
    reply_message_id: uuid.UUID
    edits: EditsOut


class SnapshotIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class SnapshotOut(BaseModel):
    id: uuid.UUID
    name: str
    ops: int


def _edits(v: svc.EditsView) -> EditsOut:
    return EditsOut(
        version_id=v.version_id,
        version_number=v.version_number,
        scope_note=(
            f"These edits belong to version {v.version_number}. A new version starts with no "
            "edits; these stay on this one."
        ),
        schema_version=v.state.version,
        batches=[
            BatchOut(
                id=b.id,
                message_id=b.message_id,
                ops=[op.model_dump(mode="json") for op in b.ops],
                undone=b.undone,
            )
            for b in v.state.batches
        ],
        effective={t.value: st for t, st in engine.effective(v.state).items()},
        can_undo=v.can_undo,
        can_redo=v.can_redo,
    )


def _snapshot(row: EditSnapshot) -> SnapshotOut:
    return SnapshotOut(
        id=row.id, name=row.name, ops=engine.EditList.model_validate(row.edit_list).op_count
    )


@router.post("/songs/{song_id}/chat")
async def chat(
    song_id: uuid.UUID, body: ChatIn, s: SessionDep, p: PrincipalDep, providers: ProvidersDep
) -> ChatOut:
    """One chat message: routed, answered, and (for mix edits) applied to the current version."""
    try:
        r = await svc.chat(s, p, song_id, message=body.message, llm=providers.llm)
    except (songs.NotFound, songs.Conflict, songs.InvalidInput) as exc:
        raise _http(exc) from exc
    d = r.decision
    return ChatOut(
        kind=d.kind,
        reply=d.reply,
        applied=[op.model_dump(mode="json") for op in d.validated.ops],
        clamped=d.validated.clamped,
        rejected=d.validated.rejected,
        regeneration=(
            RegenerationProposal(
                entry_stage=d.regeneration.entry_stage,
                rationale=d.regeneration.rationale,
                needs_gpu=d.needs_gpu,
                edits_left_behind=r.edits.state.op_count,
            )
            if d.regeneration
            else None
        ),
        question=d.question,
        user_message_id=r.user_message.id,
        reply_message_id=r.reply_message.id,
        edits=_edits(r.edits),
    )


@router.get("/songs/{song_id}/edits")
async def get_edits(song_id: uuid.UUID, s: SessionDep, p: PrincipalDep) -> EditsOut:
    try:
        return _edits(await svc.view(s, p, song_id))
    except (songs.NotFound, songs.Conflict) as exc:
        raise _http(exc) from exc


@router.post("/songs/{song_id}/edits/undo")
async def undo(song_id: uuid.UUID, s: SessionDep, p: PrincipalDep) -> EditsOut:
    try:
        return _edits(await svc.step(s, p, song_id, back=True))
    except (songs.NotFound, songs.Conflict) as exc:
        raise _http(exc) from exc


@router.post("/songs/{song_id}/edits/redo")
async def redo(song_id: uuid.UUID, s: SessionDep, p: PrincipalDep) -> EditsOut:
    try:
        return _edits(await svc.step(s, p, song_id, back=False))
    except (songs.NotFound, songs.Conflict) as exc:
        raise _http(exc) from exc


@router.post("/songs/{song_id}/snapshots", status_code=status.HTTP_201_CREATED)
async def take_snapshot(
    song_id: uuid.UUID, body: SnapshotIn, s: SessionDep, p: PrincipalDep
) -> SnapshotOut:
    try:
        return _snapshot(await svc.snapshot(s, p, song_id, name=body.name))
    except (songs.NotFound, songs.Conflict, songs.InvalidInput) as exc:
        raise _http(exc) from exc


@router.get("/songs/{song_id}/snapshots")
async def list_snapshots(song_id: uuid.UUID, s: SessionDep, p: PrincipalDep) -> list[SnapshotOut]:
    try:
        return [_snapshot(r) for r in await svc.snapshots(s, p, song_id)]
    except (songs.NotFound, songs.Conflict) as exc:
        raise _http(exc) from exc


@router.post("/songs/{song_id}/snapshots/{snapshot_id}/restore")
async def restore_snapshot(
    song_id: uuid.UUID, snapshot_id: uuid.UUID, s: SessionDep, p: PrincipalDep
) -> EditsOut:
    try:
        return _edits(await svc.restore(s, p, song_id, snapshot_id))
    except (songs.NotFound, songs.Conflict) as exc:
        raise _http(exc) from exc
