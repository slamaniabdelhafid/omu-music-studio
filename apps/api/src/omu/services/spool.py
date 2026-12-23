"""Spool copies of GPU downloads, and the one automatic removal the owner allowed on the PC
(D-060 item 15).

The GPU client lands every output in `GPU_SPOOL_DIR`, verified from disk, before the host may
delete its copy. When the pipeline then stores that audio, `release_if_stored` removes the
spool copy, but ONLY if the stored file, re-hashed from disk, has exactly the spool copy's
sha256 (also re-hashed from disk). A mismatch, a missing stored file, a missing or unreadable
spool file, or audio stored in another form (e.g. converted) all keep the spool copy, for the
sweep to report and the owner to remove by hand. Nothing else on the PC is removed
automatically.
"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

from omu.observability import get_logger

log = get_logger("omu.spool")
_lock = threading.Lock()
_landed: dict[str, Path] = {}  # sha256 -> spool file, for this process's downloads


def register(sha256: str, path: Path) -> None:
    """Called by the GPU client when an output has landed, verified from disk."""
    with _lock:
        _landed[sha256] = path


def _hash_file(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def release_if_stored(stored_file: Path, expected_sha256: str) -> bool:
    """Remove the spool copy of `expected_sha256` if `stored_file` on disk matches it.
    Returns True only when a spool copy was removed."""
    with _lock:
        spool_file = _landed.get(expected_sha256)
    if spool_file is None:
        return False  # not a GPU download (or from another process): nothing to do
    stored_sha = _hash_file(stored_file)
    spool_sha = _hash_file(spool_file)
    if stored_sha is None or spool_sha is None or not (stored_sha == spool_sha == expected_sha256):
        log.warning(
            "spool.kept",
            spool_file=str(spool_file),
            reason="stored file missing or different" if spool_sha else "spool file unreadable",
        )
        return False
    try:
        spool_file.unlink()
    except OSError:
        return False
    with _lock:
        _landed.pop(expected_sha256, None)
    folder = spool_file.parent
    try:
        folder.rmdir()  # only if now empty (e.g. all stems of a job are stored)
    except OSError:
        pass
    log.info("spool.released", spool_file=str(spool_file))
    return True


def spool_bytes(spool_dir: Path) -> int:
    if not spool_dir.is_dir():
        return 0
    return sum(f.stat().st_size for f in spool_dir.rglob("*") if f.is_file())
