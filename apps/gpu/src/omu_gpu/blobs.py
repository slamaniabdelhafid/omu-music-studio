"""Chunked, resumable input uploads, addressed by their sha256 (D-058).

RunPod's proxy cuts any request after 100 s, so a 50 MB reference can't safely go in one
request from a home connection. The client sends 8 MiB chunks with a Content-Range; HEAD tells
it how much already arrived, so an interrupted upload resumes. The finished file must hash to
its name and look like audio, or it is deleted. The same file is uploaded once per run, not
once per take.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

SHA256 = re.compile(r"^[0-9a-f]{64}$")


class BlobError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def looks_like_audio(head: bytes) -> bool:
    return (
        (head[:4] == b"RIFF" and head[8:12] == b"WAVE")
        or head[:4] in (b"fLaC", b"OggS", b"\x1a\x45\xdf\xa3")
        or head[:3] == b"ID3"
        or head[4:8] == b"ftyp"
        or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)
    )


def looks_like_zip(head: bytes) -> bool:
    return head[:4] == b"PK"


class BlobStore:
    """Audio up to max_bytes; a zip (a voice model or the owner's recordings, D-161) up to
    max_model_bytes. 0 refuses zips."""

    def __init__(self, root: Path, max_bytes: int, max_model_bytes: int = 0) -> None:
        self.root = root
        self.max_bytes = max_bytes
        self.max_model_bytes = max_model_bytes
        root.mkdir(parents=True, exist_ok=True)

    def _check(self, sha: str) -> None:
        if not SHA256.match(sha):
            raise BlobError(400, "blob id must be a lowercase sha256")

    def path(self, sha: str) -> Path:
        self._check(sha)
        return self.root / f"{sha}.bin"

    def state(self, sha: str) -> tuple[int, bool] | None:
        """(bytes received, complete) or None if nothing arrived yet."""
        done = self.path(sha)
        if done.is_file():
            return done.stat().st_size, True
        part = self.root / f"{sha}.part"
        return (part.stat().st_size, False) if part.is_file() else None

    def put_chunk(self, sha: str, start: int, data: bytes, total: int) -> tuple[int, bool]:
        self._check(sha)
        if self.path(sha).is_file():
            return total, True  # already complete (a retried last chunk)
        part = self.root / f"{sha}.part"
        first = data[:4] if start == 0 else (part.read_bytes()[:4] if part.is_file() else b"")
        limit = (
            self.max_model_bytes
            if looks_like_zip(first) and self.max_model_bytes
            else self.max_bytes
        )
        if total > limit:
            raise BlobError(413, f"blob larger than {limit} bytes")
        have = part.stat().st_size if part.is_file() else 0
        if start != have:
            raise BlobError(409, f"expected the chunk at offset {have}")
        if start + len(data) > total:
            raise BlobError(400, "chunk runs past the declared total")
        with part.open("ab") as f:
            f.write(data)
        have += len(data)
        if have < total:
            return have, False
        digest = hashlib.sha256()
        with part.open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                digest.update(block)
            f.seek(0)
            head = f.read(16)
        if digest.hexdigest() != sha:
            part.unlink()
            raise BlobError(422, "content does not match its sha256; upload it again")
        is_zip = looks_like_zip(head) and self.max_model_bytes > 0
        if not (is_zip or looks_like_audio(head)):
            part.unlink()
            raise BlobError(415, "not a supported audio file")
        limit = self.max_model_bytes if is_zip else self.max_bytes
        if total > limit:
            part.unlink()
            raise BlobError(413, f"blob larger than {limit} bytes")
        part.rename(self.path(sha))
        return have, True

    def sweep(self, older_than_s: float, keep: frozenset[str] = frozenset()) -> int:
        """Remove blobs (complete or partial) untouched for `older_than_s`, except `keep` (the
        sha256s a queued or running job still needs). Returns bytes freed."""
        cutoff = time.time() - older_than_s
        freed = 0
        for f in self.root.iterdir():
            if f.stem in keep:
                continue
            if f.is_file() and f.stat().st_mtime < cutoff:
                freed += f.stat().st_size
                f.unlink(missing_ok=True)
        return freed
