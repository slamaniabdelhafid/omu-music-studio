"""The edit list of one song version: apply, undo, redo, snapshots (OMU_CHANGES §3-§4, D-077).

Pure functions on an immutable `EditList`; nothing here touches audio or the database. The list
is non-destructive: undo marks a batch undone and redo brings it back, so nothing is lost until
a new batch is applied after an undo (as in any editor, that drops the undone batches from the
redo history; they stay in snapshots taken before). Each batch is what one message (or one hand
edit) produced. `effective` folds the active ops into what the preview and the server render
need per track; the renderers themselves come with the Studio.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from omu.edits.ops import EDIT_OPS_VERSION, EditOp, Track


class Batch(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    message_id: uuid.UUID | None = None  # the chat message that produced it; None = by hand
    ops: list[EditOp]
    applied_at: datetime
    undone: bool = False


class EditList(BaseModel):
    """Stored as JSON in mix_states.edit_list; `version` is the op schema's version."""

    version: int = EDIT_OPS_VERSION
    batches: list[Batch] = Field(default_factory=list)

    @property
    def active_ops(self) -> list[EditOp]:
        return [op for b in self.batches if not b.undone for op in b.ops]

    @property
    def op_count(self) -> int:
        return len(self.active_ops)


class NothingTo(LookupError):
    """Undo with nothing applied, or redo with nothing undone."""


def apply(
    state: EditList,
    ops: list[EditOp],
    *,
    message_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> tuple[EditList, Batch]:
    """A new state with `ops` as one batch. Undone batches are dropped from the redo history."""
    if not ops:
        raise ValueError("a batch needs at least one op")
    batch = Batch(message_id=message_id, ops=ops, applied_at=now or datetime.now(UTC))
    kept = [b for b in state.batches if not b.undone]
    return state.model_copy(update={"batches": [*kept, batch]}), batch


def undo(state: EditList) -> tuple[EditList, Batch]:
    """Undo the most recent batch that is still applied."""
    for i in range(len(state.batches) - 1, -1, -1):
        if not state.batches[i].undone:
            done = state.batches[i].model_copy(update={"undone": True})
            batches = [*state.batches[:i], done, *state.batches[i + 1 :]]
            return state.model_copy(update={"batches": batches}), done
    raise NothingTo("nothing to undo")


def redo(state: EditList) -> tuple[EditList, Batch]:
    """Re-apply the earliest undone batch (undone batches always sit at the end)."""
    for i, b in enumerate(state.batches):
        if b.undone:
            back = b.model_copy(update={"undone": False})
            batches = [*state.batches[:i], back, *state.batches[i + 1 :]]
            return state.model_copy(update={"batches": batches}), back
    raise NothingTo("nothing to redo")


class TrackSettings(BaseModel):
    gain_db: float = 0.0
    pan: float = 0.0
    muted: bool = False
    soloed: bool = False
    pitch_semitones: float = 0.0
    stretch_ratio: float = 1.0
    chain: list[dict[str, Any]] = Field(default_factory=list)  # eq, compress, effects, filters
    automation: list[dict[str, Any]] = Field(default_factory=list)
    sample: dict[str, Any] = Field(default_factory=dict)


def effective(state: EditList) -> dict[Track, TrackSettings]:
    """Fold the active ops, in order, into per-track settings: gains add up (then clamp to the
    op's range), pan, mute and solo take the last value, processors and automation stack."""
    tracks: dict[Track, TrackSettings] = {}
    for op in state.active_ops:
        t = tracks.setdefault(op.track, TrackSettings())
        match op.op:
            case "set_gain" if op.range is None:
                t.gain_db = min(max(t.gain_db + op.db, -24.0), 12.0)
            case "set_pan" if op.range is None:
                t.pan = op.pan
            case "mute":
                t.muted = op.muted
            case "solo":
                t.soloed = op.soloed
            case "pitch_shift":
                t.pitch_semitones = min(max(t.pitch_semitones + op.semitones, -12.0), 12.0)
            case "time_stretch":
                t.stretch_ratio = op.ratio
            case "automation_point":
                t.automation.append(op.model_dump(exclude={"track"}))
            case "sample_chop" | "sample_loop" | "sample_place":
                t.sample.update(op.model_dump(exclude={"track", "op", "range"}))
            case _:  # eq, compress, add_effect, filter, and ranged gain/pan
                t.chain.append(op.model_dump(exclude={"track"}))
    return tracks


class Snapshot(BaseModel):
    """A named, restorable copy of an edit list ("nothing is lost")."""

    name: str = Field(min_length=1, max_length=80)
    edit_list: EditList
    taken_at: datetime


def take_snapshot(state: EditList, name: str, now: datetime | None = None) -> Snapshot:
    return Snapshot(name=name.strip(), edit_list=state, taken_at=now or datetime.now(UTC))


def restore(snapshot: Snapshot) -> EditList:
    return snapshot.edit_list.model_copy(deep=True)
