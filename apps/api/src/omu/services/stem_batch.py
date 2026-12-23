"""Batch stem separation for a GPU session (D-125): give every song REAL stems in one go.

A song made between GPU sessions has mock stems (the whole mix at half volume, D-119), or none.
During a session this separates, one song at a time, the take each song's mix was made from (the
stems' source, or the version's master) with the real separator (Demucs on the pod):

- **The plan** (`plan`, also `--dry-run`) lists every song's current version whose stems aren't
  real. It needs no GPU and changes nothing.
- **A real run** refuses unless the separator is real AND the GPU service answers healthy.
- **Per song:** separate, store four new `stem` assets (`meta.separator = "demucs"`), point
  the version's mixing output at them (replacing the mock-stem reference), and swap the mock
  stems for the real ones in the song's Studio project, if it has one. One transaction.
  No audio file is changed or deleted: the master, the takes and the old mock stems all stay.
- **Resumable:** a song with real stems is skipped, so running it again continues where it stopped.
- **Stops at the first error,** with the song and the reason, so a failing pod doesn't burn money on
  the rest of the list.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.db.models import Asset, Song, SongVersion, StageOutput, StudioProject
from omu.db.models.enums import AssetKind, AssetStatus, Stage
from omu.pipeline.schemas import MixOutput
from omu.providers.registry import Providers

STEMS = ("vocals", "drums", "bass", "other")
REAL = "demucs"


@dataclass
class Candidate:
    song_id: uuid.UUID
    title: str
    version_id: uuid.UUID
    version_number: int
    generation_id: uuid.UUID
    source_asset_id: uuid.UUID  # what gets separated
    source_label: str  # "the chosen take" or "the master"
    status: str  # "mock" | "unknown" | "missing" | "partial"
    duration_s: float | None
    old_stems: dict[str, uuid.UUID] = field(default_factory=dict)


@dataclass
class Plan:
    todo: list[Candidate]
    real: list[str]  # titles of songs that already have real stems
    no_audio: list[str]  # titles of songs with no finished audio


def _status(stems: dict[str, Asset]) -> str:
    if not stems:
        return "missing"
    seps = {(a.meta or {}).get("separator") for a in stems.values()}
    if seps == {REAL} and set(stems) >= set(STEMS):
        return "real"
    if seps == {REAL}:
        return "partial"
    return "mock" if "mock" in seps else "unknown"


async def plan(s: AsyncSession) -> Plan:
    """Every song's current version, sorted by title: those without real stems are to do."""
    todo: list[Candidate] = []
    real: list[str] = []
    no_audio: list[str] = []
    songs = (await s.scalars(select(Song).order_by(Song.title, Song.id))).all()
    for song in songs:
        if song.current_version_id is None:
            continue
        version = await s.get(SongVersion, song.current_version_id)
        if version is None:
            continue
        mixing = await s.scalar(
            select(StageOutput).where(
                StageOutput.generation_id == version.generation_id,
                StageOutput.stage == Stage.MIXING,
            )
        )
        stems: dict[str, Asset] = {}
        if mixing is not None and mixing.output:
            ids = MixOutput.model_validate(mixing.output).stem_asset_ids
            for name, asset_id in ids.items():
                a = await s.get(Asset, asset_id)
                if a is not None and a.status == AssetStatus.READY:
                    stems[name] = a
        status = _status(stems)
        if status == "real":
            real.append(song.title)
            continue
        # The take the mix was made from (the stems' source), else the version's master.
        source_id = next((a.source_asset_id for a in stems.values() if a.source_asset_id), None)
        label = "the chosen take"
        source = await s.get(Asset, source_id) if source_id else None
        if source is None or source.status != AssetStatus.READY:
            source = (
                await s.get(Asset, version.master_asset_id) if version.master_asset_id else None
            )
            label = "the master"
        if source is None or source.status != AssetStatus.READY:
            no_audio.append(song.title)
            continue
        todo.append(
            Candidate(
                song_id=song.id,
                title=song.title,
                version_id=version.id,
                version_number=version.version_number,
                generation_id=version.generation_id,
                source_asset_id=source.id,
                source_label=label,
                status=status,
                duration_s=source.duration_s,
                old_stems={k: a.id for k, a in stems.items()},
            )
        )
    return Plan(todo, real, no_audio)


async def separate_one(s: AsyncSession, providers: Providers, c: Candidate) -> dict[str, uuid.UUID]:
    """Separate one song and switch it to the new stems, in one commit. Raises on any failure, in
    which case nothing is switched (the new files, if any were written, are just unused)."""
    from omu.studio.jobs import save_asset

    source = await s.get(Asset, c.source_asset_id)
    assert source is not None
    import asyncio

    from omu.audio_codec import to_wav

    # WAV, as the mixing stage hands the separator (takes are stored as FLAC, D-053).
    audio = await asyncio.to_thread(to_wav, await providers.storage.get(source.storage_key))
    stems = await providers.separator.separate(audio)
    name = getattr(providers.separator, "NAME", "unknown")
    if set(stems) < set(STEMS):
        raise RuntimeError(f"the separator returned {sorted(stems)}, not {list(STEMS)}")
    new: dict[str, uuid.UUID] = {}
    made: dict[str, Asset] = {}
    for stem in STEMS:
        asset = await save_asset(
            s,
            providers,
            workspace_id=source.workspace_id,
            kind=AssetKind.STEM,
            data=stems[stem],
            content_type="audio/wav",
            stem_name=stem,
            source_asset_id=source.id,
            meta={
                "separator": name,
                "origin": "stem_batch",
                "replaces": str(c.old_stems.get(stem)),
            },
        )
        new[stem] = asset.id
        made[stem] = asset
    # The version's mixing output now points at the real stems (the mock ones stay on disk).
    mixing = await s.scalar(
        select(StageOutput).where(
            StageOutput.generation_id == c.generation_id, StageOutput.stage == Stage.MIXING
        )
    )
    if mixing is not None and mixing.output:
        out = dict(mixing.output)
        out["stem_asset_ids"] = {k: str(v) for k, v in new.items()}
        out["stems_replaced"] = {k: str(v) for k, v in c.old_stems.items()}
        mixing.output = out
    # The song's Studio project: clips that used a mock stem now use the real one.
    swap = {str(c.old_stems[k]): str(new[k]) for k in c.old_stems if k in new}
    project = await s.scalar(select(StudioProject).where(StudioProject.song_id == c.song_id))
    if project is not None and not any(
        cl.get("asset_id") in swap
        for t in project.data.get("tracks", [])
        for cl in t.get("clips", [])
    ):
        # The mock tracks were hidden (D-129): add the real stems as tracks instead.
        from omu.services.studio import reconcile_stems
        from omu.studio.model import ProjectDoc

        fixed = reconcile_stems(ProjectDoc.model_validate(project.data), made)
        if fixed is not None:
            note = "Separated in a GPU session (Demucs)."
            fixed = fixed.model_copy(
                update={
                    "tracks": [
                        t.model_copy(update={"source_note": note})
                        if t.clips and all(cl.asset_id in set(new.values()) for cl in t.clips)
                        else t
                        for t in fixed.tracks
                    ]
                }
            )
            project.data = fixed.model_dump(mode="json")
            project.revision += 1
    elif project is not None and swap:
        data: dict[str, Any] = dict(project.data)
        note = "Separated in a GPU session (Demucs)."
        tracks = []
        for t in data.get("tracks", []):
            clips = [
                {**cl, "asset_id": swap.get(cl.get("asset_id"), cl.get("asset_id"))}
                for cl in t.get("clips", [])
            ]
            changed = any(cl.get("asset_id") in swap for cl in t.get("clips", []))
            tracks.append({**t, "clips": clips, **({"source_note": note} if changed else {})})
        data["tracks"] = tracks
        data["meta"] = {**data.get("meta", {}), "stems": "real"}
        project.data = data
        project.revision += 1
    await s.commit()
    return new


@dataclass
class Outcome:
    done: list[tuple[str, float]]  # (title, seconds)
    failed: tuple[str, str] | None  # (title, reason)
    seconds: float
    cost_usd: float


async def run(
    s_factory: Callable[[], Any],
    providers: Providers,
    todo: list[Candidate],
    *,
    rate_usd_per_hr: float,
    say: Callable[[str], None] = print,
    clock: Callable[[], float] = time.monotonic,
    healthy: Callable[[], Awaitable[bool]] | None = None,
) -> Outcome:
    """One song at a time; stops at the first error. `healthy` is checked before each song."""
    started = clock()
    done: list[tuple[str, float]] = []
    for i, c in enumerate(todo, 1):
        if healthy is not None and not await healthy():
            return Outcome(
                done,
                (c.title, "the GPU service is no longer healthy"),
                clock() - started,
                (clock() - started) / 3600 * rate_usd_per_hr,
            )
        t0 = clock()
        say(
            f"[{i}/{len(todo)}] {c.title} (v{c.version_number}, {c.status} stems, "
            f"from {c.source_label})..."
        )
        try:
            async with s_factory() as s:
                await separate_one(s, providers, c)
        except Exception as exc:
            spent = clock() - started
            reason = f"{type(exc).__name__}: {str(exc)[:300]}"
            say(f"STOPPED at {c.title}: {reason}")
            return Outcome(done, (c.title, reason), spent, spent / 3600 * rate_usd_per_hr)
        took = clock() - t0
        done.append((c.title, took))
        spent = clock() - started
        say(
            f"  done in {took:.0f} s. Total {spent / 60:.1f} min, "
            f"about ${spent / 3600 * rate_usd_per_hr:.2f} of GPU time so far."
        )
    spent = clock() - started
    return Outcome(done, None, spent, spent / 3600 * rate_usd_per_hr)
