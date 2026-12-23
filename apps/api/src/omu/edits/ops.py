"""Edit operations: the typed, versioned language of chat and hand edits (OMU_CHANGES §4, D-077).

A song version's mix is a non-destructive list of these ops. The LLM never edits audio: it
proposes ops as plain JSON, and `validate_ops` turns that into typed ops under guard rails in
code, as elsewhere in the pipeline:

- unknown ops, unknown fields and unknown tracks are **rejected**, with a reason;
- numbers outside an op's range are **clamped** to it, with a note saying so (an automation
  point's value by its parameter's range, D-083); NaN and infinity are **rejected**;
- a time range must lie inside the song (it is rejected otherwise);
- a track must exist on this version (no stems yet means only the whole mix, "mix");
- one message may add at most MAX_OPS_PER_MESSAGE ops, a version at most MAX_OPS_PER_VERSION.
"""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

EDIT_OPS_VERSION = 1
MAX_OPS_PER_MESSAGE = 8
MAX_OPS_PER_VERSION = 64


class Track(StrEnum):
    """What an op acts on: one of a version's tracks (song_tracks roles), or the whole mix."""

    MIX = "mix"  # the bus: the only track a version has before it has stems
    VOCAL_GUIDE = "vocal_guide"
    VOCAL_USER = "vocal_user"
    DRUMS = "drums"
    BASS = "bass"
    OTHER = "other"
    SAMPLE = "sample"
    FX = "fx"


class TimeRange(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> TimeRange:
        if self.end_s <= self.start_s:
            raise ValueError("range end must be after its start")
        return self


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    # field -> (low, high): values outside are clamped by validate_ops, with a note.
    BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {}
    track: Track
    range: TimeRange | None = None


class SetGain(_Op):
    BOUNDS: ClassVar = {"db": (-24.0, 12.0)}
    op: Literal["set_gain"]
    db: float


class SetPan(_Op):
    BOUNDS: ClassVar = {"pan": (-1.0, 1.0)}
    op: Literal["set_pan"]
    pan: float  # -1 left, 0 centre, 1 right


class Mute(_Op):
    op: Literal["mute"]
    muted: bool = True


class Solo(_Op):
    op: Literal["solo"]
    soloed: bool = True


class EqBand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    BOUNDS: ClassVar[dict[str, tuple[float, float]]] = {
        "freq_hz": (20.0, 20000.0),
        "gain_db": (-12.0, 12.0),
        "q": (0.1, 10.0),
    }
    kind: Literal["low_shelf", "peak", "high_shelf"]
    freq_hz: float
    gain_db: float
    q: float = 1.0


class Eq(_Op):
    op: Literal["eq"]
    bands: list[EqBand] = Field(min_length=1, max_length=6)


class Compress(_Op):
    BOUNDS: ClassVar = {
        "threshold_db": (-60.0, 0.0),
        "ratio": (1.0, 20.0),
        "attack_ms": (0.1, 200.0),
        "release_ms": (10.0, 2000.0),
    }
    op: Literal["compress"]
    threshold_db: float
    ratio: float
    attack_ms: float = 10.0
    release_ms: float = 120.0


class AddEffect(_Op):
    """Delay, reverb, chorus or saturation, over the whole track or a time range ("a delay on
    the last word of the chorus" is a delay with a range)."""

    BOUNDS: ClassVar = {"mix": (0.0, 1.0), "feedback": (0.0, 0.9), "size": (0.0, 1.0)}
    op: Literal["add_effect"]
    effect: Literal["delay", "reverb", "chorus", "saturation"]
    mix: float = 0.25
    time: Literal["1/4", "1/8", "1/8d", "1/16"] | None = None  # delay only
    feedback: float | None = None  # delay only
    size: float | None = None  # reverb only

    @model_validator(mode="after")
    def _fits_the_effect(self) -> AddEffect:
        if self.effect != "delay" and (self.time is not None or self.feedback is not None):
            raise ValueError("time and feedback apply to a delay only")
        if self.effect != "reverb" and self.size is not None:
            raise ValueError("size applies to a reverb only")
        return self


class Filter(_Op):
    BOUNDS: ClassVar = {"freq_hz": (20.0, 20000.0)}
    op: Literal["filter"]
    kind: Literal["highpass", "lowpass"]
    freq_hz: float


class PitchShift(_Op):
    BOUNDS: ClassVar = {"semitones": (-12.0, 12.0)}
    op: Literal["pitch_shift"]
    semitones: float


class TimeStretch(_Op):
    BOUNDS: ClassVar = {"ratio": (0.5, 2.0)}
    op: Literal["time_stretch"]
    ratio: float


class SampleChop(_Op):
    op: Literal["sample_chop"]
    keep: TimeRange  # the part of the sample to keep, in the sample's own time


class SampleLoop(_Op):
    BOUNDS: ClassVar = {"times": (1.0, 64.0)}
    op: Literal["sample_loop"]
    times: int


class SamplePlace(_Op):
    op: Literal["sample_place"]
    at_s: float = Field(ge=0)


# An automation point's value range depends on what it automates (D-083): the same ranges as
# set_gain and set_pan, and 0..1 for a send level.
AUTOMATION_BOUNDS: dict[str, tuple[float, float]] = {
    "gain_db": (-24.0, 12.0),
    "pan": (-1.0, 1.0),
    "send_reverb": (0.0, 1.0),
    "send_delay": (0.0, 1.0),
}


class AutomationPoint(_Op):
    op: Literal["automation_point"]
    param: Literal["gain_db", "pan", "send_reverb", "send_delay"]
    at_s: float = Field(ge=0)
    value: float

    @model_validator(mode="after")
    def _in_range(self) -> AutomationPoint:
        # validate_ops clamps first; this refuses an op built some other way out of range.
        lo, hi = AUTOMATION_BOUNDS[self.param]
        if not lo <= self.value <= hi:
            raise ValueError(f"{self.param} value must be within {lo:g}..{hi:g}")
        return self


EditOp = Annotated[
    SetGain
    | SetPan
    | Mute
    | Solo
    | Eq
    | Compress
    | AddEffect
    | Filter
    | PitchShift
    | TimeStretch
    | SampleChop
    | SampleLoop
    | SamplePlace
    | AutomationPoint,
    Field(discriminator="op"),
]
OP_ADAPTER: TypeAdapter[Any] = TypeAdapter(EditOp)
OPS: dict[str, type[_Op]] = {
    cls.model_fields["op"].annotation.__args__[0]: cls  # type: ignore[union-attr]
    for cls in (
        SetGain,
        SetPan,
        Mute,
        Solo,
        Eq,
        Compress,
        AddEffect,
        Filter,
        PitchShift,
        TimeStretch,
        SampleChop,
        SampleLoop,
        SamplePlace,
        AutomationPoint,
    )
}
SAMPLE_OPS = {"sample_chop", "sample_loop", "sample_place"}


class Validated(BaseModel):
    """What validate_ops kept, what it changed and what it refused, in plain words."""

    ops: list[EditOp] = Field(default_factory=list)
    clamped: list[str] = Field(default_factory=list)
    rejected: list[str] = Field(default_factory=list)


def _clamp(raw: dict[str, Any], bounds: dict[str, tuple[float, float]], where: str) -> list[str]:
    notes = []
    for name, (lo, hi) in bounds.items():
        value = raw.get(name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        if not math.isfinite(value):
            continue  # left as is, so validation rejects it rather than clamping NaN or infinity
        fixed = min(max(float(value), lo), hi)
        if fixed != value:
            raw[name] = int(fixed) if isinstance(value, int) else fixed
            notes.append(f"{where}: {name} {value:g} is outside {lo:g}..{hi:g}, used {fixed:g}")
    return notes


def validate_ops(
    raw_ops: list[Any],
    *,
    song_duration_s: float,
    tracks: set[Track],
    existing: int = 0,
) -> Validated:
    """Turn the LLM's (or the UI's) proposed ops into typed ones under the guard rails above.
    `tracks`: the tracks this version has; `existing`: ops already in its edit list."""
    out = Validated()
    room = max(0, min(MAX_OPS_PER_MESSAGE, MAX_OPS_PER_VERSION - existing))
    for i, item in enumerate(raw_ops):
        where = f"op {i + 1}"
        if not isinstance(item, dict):
            out.rejected.append(f"{where}: not an object")
            continue
        raw = dict(item)
        kind = raw.get("op")
        cls = OPS.get(kind) if isinstance(kind, str) else None
        if cls is None:
            out.rejected.append(f"{where}: unknown op {kind!r}")
            continue
        where = f"{where} ({kind})"
        if len(out.ops) >= room:
            out.rejected.append(
                f"{where}: too many edits (at most {MAX_OPS_PER_MESSAGE} per message and "
                f"{MAX_OPS_PER_VERSION} per version)"
            )
            continue
        notes = []
        # A model sometimes flattens a range onto the op ({"start_s": 30, "end_s": 40} instead
        # of {"range": {...}}; seen with DeepSeek, D-085). Read it as the range, and say so.
        if "range" not in raw and {"start_s", "end_s"} <= raw.keys():
            raw["range"] = {"start_s": raw.pop("start_s"), "end_s": raw.pop("end_s")}
            notes.append(f"{where}: start_s/end_s given on the op, read as its range")
        notes += _clamp(raw, cls.BOUNDS, where)
        if kind == "automation_point" and raw.get("param") in AUTOMATION_BOUNDS:
            notes += _clamp(raw, {"value": AUTOMATION_BOUNDS[raw["param"]]}, where)
        if kind == "eq" and isinstance(raw.get("bands"), list):
            raw["bands"] = [dict(b) if isinstance(b, dict) else b for b in raw["bands"]]
            for j, band in enumerate(raw["bands"]):
                if isinstance(band, dict):
                    notes += _clamp(band, EqBand.BOUNDS, f"{where} band {j + 1}")
        try:
            op = OP_ADAPTER.validate_python(raw)
        except ValidationError as exc:
            first = exc.errors()[0]
            field = ".".join(str(p) for p in first["loc"][1:]) or "op"
            out.rejected.append(f"{where}: {field}: {first['msg']}")
            continue
        if op.track not in tracks:
            have = ", ".join(sorted(t.value for t in tracks))
            out.rejected.append(
                f"{where}: this version has no {op.track.value} track (it has: {have})"
            )
            continue
        if kind in SAMPLE_OPS and op.track is not Track.SAMPLE:
            out.rejected.append(f"{where}: sample edits apply to the sample track only")
            continue
        times = [op.range.end_s] if op.range else []
        times += [getattr(op, "at_s", 0.0)]
        if any(t > song_duration_s + 1e-6 for t in times):
            out.rejected.append(
                f"{where}: {max(times):g} s is past the end of the song ({song_duration_s:g} s)"
            )
            continue
        out.ops.append(op)
        out.clamped += notes
    return out
