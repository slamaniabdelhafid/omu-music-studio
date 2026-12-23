"""Object storage. Local disk in the personal phase (D-053); S3/R2 is for the SaaS phase, behind
the same interface. Private by default; access only via signed, expiring URLs."""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlencode


@dataclass(frozen=True)
class UploadTarget:
    """Where/how the browser uploads a file directly to storage."""

    url: str
    method: str
    headers: dict[str, str] = field(default_factory=dict)
    expires_at: int = 0


class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def exists(self, key: str) -> bool: ...

    async def size(self, key: str) -> int | None: ...

    async def delete(self, key: str) -> None: ...

    def signed_download_url(self, key: str, expires_s: int = 900) -> str: ...

    def signed_upload(
        self, key: str, content_type: str, max_bytes: int, expires_s: int = 900
    ) -> UploadTarget:
        """A direct-upload target. Size limits may not be enforceable by every backend at
        upload time (an S3 presigned PUT can't), so callers re-check size on completion."""
        ...


def validate_key(key: str) -> str:
    """Storage keys are server-generated, but enforce it: no traversal, no absolute paths."""
    if not key or key.startswith(("/", "\\")) or ".." in key.split("/") or "\\" in key:
        raise ValueError(f"invalid storage key: {key!r}")
    return key


class StorageFull(RuntimeError):
    """A write would leave less free disk than the configured minimum."""


class LocalFileStorage:
    """Storage on this machine's disk: the real provider in personal mode (STORAGE_PROVIDER=
    local, D-053) and the dev/test one (mock). Signed URLs point at the API's `/files` routes
    and are HMAC-signed with APP_SECRET_KEY; GET and PUT signatures are domain-separated, so a
    download link can't be replayed as an upload.

    Writes are atomic (a temp file in the same folder, flushed to disk, then renamed over the
    target), so a crash never leaves a half-written file under a real key. A write that would
    leave less than `min_free_bytes` free on the disk is refused with StorageFull.
    """

    def __init__(
        self, root: Path, secret: str, public_base_url: str, min_free_bytes: int = 0
    ) -> None:
        self.root = root
        self._secret = secret.encode()
        self._base = public_base_url.rstrip("/")
        self.min_free_bytes = min_free_bytes

    def _path(self, key: str) -> Path:
        return self.root / validate_key(key)

    def path_of(self, key: str) -> Path:
        """Where the object lives on disk (for re-hashing a stored file from disk)."""
        return self._path(key)

    def free_bytes(self) -> int:
        self.root.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(self.root).free

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.min_free_bytes and self.free_bytes() - len(data) < self.min_free_bytes:
            raise StorageFull(
                f"not enough free disk for {len(data)} bytes: keeping at least "
                f"{self.min_free_bytes // 1024**3} GB free (LOCAL_STORAGE_MIN_FREE_GB)"
            )
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with tmp.open("wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    async def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    async def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    async def size(self, key: str) -> int | None:
        path = self._path(key)
        return path.stat().st_size if path.is_file() else None

    async def delete(self, key: str) -> None:
        from omu.studio.preview import SUFFIXES  # its light copies go with it (D-130)

        self._path(key).unlink(missing_ok=True)
        for suffix in SUFFIXES:
            self._path(key + suffix).unlink(missing_ok=True)

    def _mac(self, *parts: object) -> str:
        msg = ":".join(str(p) for p in parts).encode()
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    @staticmethod
    def _fresh(expires_at: int) -> bool:
        return expires_at >= time.time()

    def verify(self, key: str, expires_at: int, signature: str) -> bool:
        return self._fresh(expires_at) and hmac.compare_digest(
            self._mac("GET", key, expires_at), signature
        )

    def verify_upload(
        self, key: str, expires_at: int, max_bytes: int, content_type: str, signature: str
    ) -> bool:
        return self._fresh(expires_at) and hmac.compare_digest(
            self._mac("PUT", key, expires_at, max_bytes, content_type), signature
        )

    def signed_download_url(self, key: str, expires_s: int = 900) -> str:
        exp = int(time.time()) + expires_s
        query = urlencode({"exp": exp, "sig": self._mac("GET", key, exp)})
        return f"{self._base}/files/{quote(key)}?{query}"

    def signed_upload(
        self, key: str, content_type: str, max_bytes: int, expires_s: int = 900
    ) -> UploadTarget:
        validate_key(key)
        exp = int(time.time()) + expires_s
        sig = self._mac("PUT", key, exp, max_bytes, content_type)
        query = urlencode({"exp": exp, "max": max_bytes, "ct": content_type, "sig": sig})
        return UploadTarget(
            url=f"{self._base}/files/{quote(key)}?{query}",
            method="PUT",
            headers={"Content-Type": content_type},
            expires_at=exp,
        )


class InMemoryStorage:
    """Test storage."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[validate_key(key)] = (data, content_type)

    async def get(self, key: str) -> bytes:
        return self.objects[key][0]

    async def exists(self, key: str) -> bool:
        return key in self.objects

    async def size(self, key: str) -> int | None:
        obj = self.objects.get(key)
        return len(obj[0]) if obj else None

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def signed_download_url(self, key: str, expires_s: int = 900) -> str:
        return f"memory://{key}?expires_in={expires_s}"

    def signed_upload(
        self, key: str, content_type: str, max_bytes: int, expires_s: int = 900
    ) -> UploadTarget:
        return UploadTarget(
            url=f"memory://{key}", method="PUT", expires_at=int(time.time()) + expires_s
        )
