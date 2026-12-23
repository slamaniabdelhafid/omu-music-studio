"""GPU downloads of the owner's voice (a trained model, a converted vocal) don't stay in the
server's spool once stored: the one automatic removal allowed (D-060 item 15), now also on the
Studio/voice asset writer. Nothing here calls a GPU."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from omu.db.models.enums import AssetKind
from omu.providers.storage import LocalFileStorage
from omu.services import spool
from omu.studio.jobs import save_asset


class FakeSession:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None


class FakeProviders:
    def __init__(self, storage: LocalFileStorage) -> None:
        self.storage = storage


def landed(tmp_path: Path, data: bytes) -> Path:
    folder = tmp_path / "spool" / "job-1"
    folder.mkdir(parents=True)
    path = folder / "voice_model.zip"
    path.write_bytes(data)
    spool.register(hashlib.sha256(data).hexdigest(), path)
    return path


async def test_a_stored_voice_model_leaves_the_spool(tmp_path: Path) -> None:
    data = b"PK" + uuid.uuid4().bytes * 8
    path = landed(tmp_path, data)
    storage = LocalFileStorage(tmp_path / "store", "test-secret", "http://test")
    asset = await save_asset(
        FakeSession(),  # type: ignore[arg-type]
        FakeProviders(storage),  # type: ignore[arg-type]
        workspace_id=uuid.uuid4(),
        kind=AssetKind.VOICE_MODEL,
        data=data,
        content_type="application/zip",
        meta={},
    )
    assert asset.sha256 == hashlib.sha256(data).hexdigest()
    assert not path.exists() and not path.parent.exists()


async def test_a_different_stored_file_keeps_the_spool_copy(tmp_path: Path) -> None:
    data = b"PK" + uuid.uuid4().bytes * 8
    path = landed(tmp_path, data)
    storage = LocalFileStorage(tmp_path / "store", "test-secret", "http://test")
    await save_asset(
        FakeSession(),  # type: ignore[arg-type]
        FakeProviders(storage),  # type: ignore[arg-type]
        workspace_id=uuid.uuid4(),
        kind=AssetKind.VOICE_MODEL,
        data=data + b"changed",
        content_type="application/zip",
        meta={},
    )
    assert path.exists()
