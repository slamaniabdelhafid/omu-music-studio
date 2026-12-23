"""The orphan sweep (D-053): finds storage nobody needs, and removes it only on request.

`find` only reads: it lists what could go and why. `apply` takes a list that `find` produced
(normally saved to a plan file the owner has read), re-checks every item against the current
state, and removes only the items that still qualify. Nothing is ever removed on a schedule.

Categories:
- orphan_file: a file under the storage folder with no asset row, or whose row says it was
  removed (for example audio a cancelled take wrote just before it was cancelled, D-043), and
  temp files an interrupted write left behind.
- stale_upload: an upload that was started but never completed, older than 24 hours.
- failed_run_audio: audio from a run that failed or was cancelled, which no song version uses.
- gpu_spool: a job folder in the GPU spool (verified downloads, D-060) older than a day. A
  spool copy is removed automatically once its audio is stored and the stored file matches it
  from disk; what remains here didn't match (or was never stored), so it is only removed on
  --apply, after the owner has looked. Paths of this category are relative to the spool.
The GPU host's temporary files are cleaned on the host itself (D-058).
"""

from __future__ import annotations

import os
import shutil
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from omu.db.models import Asset, Candidate, Generation, SongVersion
from omu.db.models.enums import AssetKind, AssetStatus, JobStatus
from omu.studio import preview

STALE_UPLOAD_AFTER = timedelta(hours=24)
SPOOL_AFTER = timedelta(hours=24)
RUN_OUTPUT_KINDS = (
    AssetKind.CANDIDATE_AUDIO,
    AssetKind.STEM,
    AssetKind.MIX,
    AssetKind.MASTER,
    AssetKind.PREVIEW,
)
DEAD_RUN = (JobStatus.FAILED, JobStatus.CANCELLED)


@dataclass(frozen=True)
class SweepItem:
    category: str  # orphan_file | stale_upload | failed_run_audio
    path: str  # relative to the storage folder, forward slashes
    size_bytes: int | None
    reason: str
    asset_id: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_json(data: dict[str, Any]) -> SweepItem:
        return SweepItem(**data)


def _files(root: Path) -> dict[str, int]:
    if not root.exists():
        return {}
    out = {}
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            full = Path(dirpath) / name
            out[full.relative_to(root).as_posix()] = full.stat().st_size
    return out


def _used_by_versions() -> Any:
    """Asset ids a song version plays: its mix, its master, and its chosen take's audio."""
    take_audio = select(Candidate.audio_asset_id).where(
        Candidate.id.in_(select(SongVersion.selected_candidate_id))
    )
    return (
        select(SongVersion.mix_asset_id)
        .union(select(SongVersion.master_asset_id), take_audio)
        .subquery()
    )


async def _dead_run_assets(s: AsyncSession) -> list[Asset]:
    used = _used_by_versions()
    used_ids = select(used.c[0]).where(used.c[0].is_not(None))
    q = (
        select(Asset)
        .join(Generation, Generation.id == Asset.generation_id)
        .where(
            Asset.status == AssetStatus.READY,
            Asset.kind.in_(RUN_OUTPUT_KINDS),
            Generation.status.in_(DEAD_RUN),
            Asset.id.not_in(used_ids),
            # A preview goes with its source: keep it while the source is used.
            or_(Asset.source_asset_id.is_(None), Asset.source_asset_id.not_in(used_ids)),
        )
    )
    return list(await s.scalars(q))


def _spool_items(spool: Path | None) -> list[SweepItem]:
    if spool is None or not spool.is_dir():
        return []
    cutoff = time.time() - SPOOL_AFTER.total_seconds()
    items = []
    for job in sorted(spool.iterdir()):
        if job.is_dir() and job.stat().st_mtime < cutoff:
            size = sum(f.stat().st_size for f in job.rglob("*") if f.is_file())
            items.append(SweepItem("gpu_spool", job.name, size, "GPU download older than a day"))
    return items


async def find(
    sm: async_sessionmaker[AsyncSession], root: Path, spool: Path | None = None
) -> list[SweepItem]:
    """Read-only: everything the sweep could remove, with the reason. Deletes nothing."""
    files = _files(root)
    items: list[SweepItem] = _spool_items(spool)
    async with sm() as s:
        rows = {
            key: (aid, st)
            for aid, key, st in (
                await s.execute(select(Asset.id, Asset.storage_key, Asset.status))
            ).all()
        }
        for path, size in sorted(files.items()):
            name = path.rsplit("/", 1)[-1]
            # A Studio preview or peaks file (D-130) belongs to its original: it is kept or
            # swept with it, never on its own while the original is live.
            row = rows.get(preview.source_key(path) or path)
            if name.startswith(".") and name.endswith(".tmp"):
                items.append(
                    SweepItem("orphan_file", path, size, "temp file left by an interrupted write")
                )
            elif row is None:
                items.append(SweepItem("orphan_file", path, size, "file with no asset row"))
            elif row[1] is AssetStatus.DELETED:
                items.append(
                    SweepItem(
                        "orphan_file", path, size, "file of an asset marked removed", str(row[0])
                    )
                )
        stale = await s.scalars(
            select(Asset).where(
                Asset.status == AssetStatus.PENDING_UPLOAD,
                Asset.created_at < func.now() - STALE_UPLOAD_AFTER,
            )
        )
        for a in stale:
            items.append(
                SweepItem(
                    "stale_upload",
                    a.storage_key,
                    files.get(a.storage_key),
                    "upload started over 24 h ago and never completed",
                    str(a.id),
                )
            )
        for a in await _dead_run_assets(s):
            items.append(
                SweepItem(
                    "failed_run_audio",
                    a.storage_key,
                    files.get(a.storage_key, a.size_bytes),
                    f"{a.kind.value} from a failed or cancelled run; no song version uses it",
                    str(a.id),
                )
            )
    return items


@dataclass
class ApplyResult:
    removed: list[SweepItem]
    skipped: list[tuple[SweepItem, str]]

    @property
    def freed_bytes(self) -> int:
        return sum(i.size_bytes or 0 for i in self.removed)


def _safe_path(root: Path, rel: str) -> Path:
    path = (root / rel).resolve()
    if root.resolve() not in path.parents:
        raise ValueError(f"path outside the storage folder: {rel}")
    return path


async def _still_qualifies(
    s: AsyncSession, root: Path, item: SweepItem, spool: Path | None
) -> str | None:
    """None if the item may be removed now, else why it's skipped."""
    if item.category == "gpu_spool":
        if spool is None:
            return "no spool folder given"
        folder = _safe_path(spool, item.path)
        if not folder.is_dir():
            return "folder is already gone"
        if folder.stat().st_mtime >= time.time() - SPOOL_AFTER.total_seconds():
            return "folder was written to recently"
        return None
    path = _safe_path(root, item.path)
    if item.category == "orphan_file":
        if not path.is_file():
            return "file is already gone"
        key = preview.source_key(item.path) or item.path  # a preview goes with its original
        row = await s.scalar(select(Asset).where(Asset.storage_key == key))
        if row is not None and row.status is not AssetStatus.DELETED:
            return "an asset row uses this file now"
        return None
    if item.asset_id is None:
        return "item has no asset id"
    asset = await s.get(Asset, uuid.UUID(item.asset_id))
    if asset is None or asset.storage_key != item.path:
        return "asset row changed"
    if item.category == "stale_upload":
        old = await s.scalar(
            select(Asset.id).where(
                Asset.id == asset.id,
                Asset.status == AssetStatus.PENDING_UPLOAD,
                Asset.created_at < func.now() - STALE_UPLOAD_AFTER,
            )
        )
        return None if old is not None else "upload was completed or removed"
    if item.category == "failed_run_audio":
        dead = {a.id for a in await _dead_run_assets(s)}
        return (
            None
            if asset.id in dead
            else "a song version uses it now, or its run is no longer failed"
        )
    return f"unknown category {item.category!r}"


async def apply(
    sm: async_sessionmaker[AsyncSession],
    root: Path,
    items: list[SweepItem],
    spool: Path | None = None,
) -> ApplyResult:
    """Remove exactly these items, each only if it still qualifies."""
    result = ApplyResult([], [])
    now = datetime.now(UTC).isoformat()
    async with sm() as s:
        for item in items:
            try:
                why = await _still_qualifies(s, root, item, spool)
            except ValueError as exc:
                why = str(exc)
            if why is not None:
                result.skipped.append((item, why))
                continue
            if item.category == "gpu_spool" and spool is not None:
                shutil.rmtree(_safe_path(spool, item.path), ignore_errors=True)
                result.removed.append(item)
                continue
            _safe_path(root, item.path).unlink(missing_ok=True)
            if item.asset_id is not None:
                asset = await s.get(Asset, uuid.UUID(item.asset_id))
                if asset is not None and asset.status is not AssetStatus.DELETED:
                    asset.status = AssetStatus.DELETED
                    asset.meta = {
                        **asset.meta,
                        "removed_by": f"sweep:{item.category}",
                        "removed_at": now,
                    }
            result.removed.append(item)
        await s.commit()
    return result
