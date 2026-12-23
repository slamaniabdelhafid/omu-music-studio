"""Serves and accepts LocalFileStorage objects behind HMAC-signed, expiring URLs. Mounted when
storage is on this machine (STORAGE_PROVIDER=local in personal mode, or mock in dev and tests;
D-053). An S3/R2 provider in the SaaS phase would hand out presigned URLs instead."""

from __future__ import annotations

import mimetypes
import re
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import FileResponse

from omu.observability import get_logger
from omu.providers.storage import LocalFileStorage, StorageFull, validate_key
from omu.studio import preview

router = APIRouter(tags=["files"], include_in_schema=False)
log = get_logger(__name__)

_UNSAFE_NAME = re.compile(r"[^\w .,()'-]+")


def download_name(requested: str, key: str) -> str:
    """A safe file name for Content-Disposition (D-114): word characters (any script), spaces and
    a little punctuation; no path, quotes or control characters; the stored file's extension."""
    ext = PurePosixPath(key).suffix
    name = _UNSAFE_NAME.sub("", requested).strip(" .")[:120].strip(" .")
    if not name:
        name = PurePosixPath(key).stem or "audio"
    if ext and not name.lower().endswith(ext.lower()):
        name += ext
    return name


def _storage(request: Request, key: str) -> LocalFileStorage:
    storage = request.app.state.providers.storage
    if not isinstance(storage, LocalFileStorage):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        validate_key(key)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from exc
    return storage


@router.get("/files/{key:path}")
async def get_object(
    key: str, exp: int, sig: str, request: Request, dl: str | None = None
) -> Response:
    """Streams the file from disk and answers Range requests (206), so players can seek (D-114).
    `dl` asks the browser to save it under that name; it isn't signed because it changes only
    how the file is saved, not who may read it."""
    storage = _storage(request, key)
    if not storage.verify(key, exp, sig):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid or expired link")
    path = storage.path_of(key)
    if not path.is_file():
        try:
            made = await preview.ensure(storage, key)
        except Exception as exc:  # a full disk, an unreadable original: the original still plays
            log.warning("preview.build_failed", key=key, error=str(exc)[:300])
            made = False
        if not made:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    media = mimetypes.guess_type(key)[0] or "application/octet-stream"
    if key.endswith(preview.PEAKS_SUFFIX):
        media = "application/json"
    # A key never changes content (each asset is written once under its own id): the browser
    # may keep it. Starlette adds the ETag and Last-Modified; Range requests get a 206.
    headers = {"Cache-Control": "private, max-age=31536000, immutable"}
    if dl is not None:
        return FileResponse(
            path, media_type=media, filename=download_name(dl, key), headers=headers
        )
    return FileResponse(path, media_type=media, headers=headers)


@router.put("/files/{key:path}", status_code=status.HTTP_204_NO_CONTENT)
async def put_object(key: str, exp: int, max: int, ct: str, sig: str, request: Request) -> Response:
    """Mimics a presigned upload: signature binds key, expiry, size cap, and content type."""
    storage = _storage(request, key)
    if not storage.verify_upload(key, exp, max, ct, sig):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid or expired upload link")
    if request.headers.get("content-type", "").split(";")[0].strip() != ct:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "content type does not match the upload")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > max:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "file too large")
    try:
        await storage.put(key, bytes(body), ct)
    except StorageFull as exc:
        raise HTTPException(status.HTTP_507_INSUFFICIENT_STORAGE, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
