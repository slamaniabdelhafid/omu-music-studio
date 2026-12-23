"""Light Studio audio (D-130): the compressed preview and the waveform peaks are made on first
request from the original, are sample-aligned with it, are cached by the browser, and go when
the original is deleted."""

from __future__ import annotations

import base64
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omu.api.routes import files
from omu.providers.storage import LocalFileStorage
from omu.studio import preview

_spec = importlib.util.spec_from_file_location(
    "make_song", Path(__file__).resolve().parents[2] / "scripts" / "bench" / "make_song.py"
)
assert _spec and _spec.loader
make_song = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_song)

KEY = "ws/a/master/song.flac"
RATE = 48000


@pytest.fixture(scope="module")
def song() -> np.ndarray:
    return np.asarray(make_song.song(seconds=8, rate=RATE))


@pytest.fixture
def setup(tmp_path: Path, song: np.ndarray) -> tuple[TestClient, LocalFileStorage]:
    storage = LocalFileStorage(tmp_path, "s" * 40, "http://t")
    path = storage.path_of(KEY)
    path.parent.mkdir(parents=True)
    sf.write(path, song, RATE, format="FLAC", subtype="PCM_24")
    app = FastAPI()
    app.include_router(files.router)
    app.state.providers = SimpleNamespace(storage=storage)
    return TestClient(app), storage


def _url(storage: LocalFileStorage, key: str) -> str:
    parts = urlsplit(storage.signed_download_url(key))
    return f"{parts.path}?{parts.query}"


def test_the_preview_is_made_on_first_request_small_and_aligned(
    setup: tuple[TestClient, LocalFileStorage], song: np.ndarray
) -> None:
    client, storage = setup
    original = storage.path_of(KEY).stat().st_size
    r = client.get(_url(storage, KEY + preview.PREVIEW_SUFFIX))
    assert r.status_code == 200 and r.headers["content-type"] == "audio/ogg"
    assert "immutable" in r.headers["cache-control"] and r.headers["etag"]
    assert len(r.content) < original / 3
    y, rate = sf.read(io.BytesIO(r.content), always_2d=True)
    assert rate == RATE and y.shape == song.shape  # same length: nothing added or dropped
    # Sample-aligned: the best lag between the preview and the original is 0.
    a, b = song[RATE : RATE * 2, 0], y[:, 0]
    best = max(range(-300, 301), key=lambda k: float(np.dot(a, b[RATE + k : RATE * 2 + k])))
    assert best == 0
    # Made once: it is now a file on disk next to the original.
    assert storage.path_of(KEY + preview.PREVIEW_SUFFIX).is_file()


def test_the_peaks_describe_the_audio(
    setup: tuple[TestClient, LocalFileStorage], song: np.ndarray
) -> None:
    client, storage = setup
    r = client.get(_url(storage, KEY + preview.PEAKS_SUFFIX))
    assert r.status_code == 200 and r.headers["content-type"] == "application/json"
    p = r.json()
    assert (p["rate"], p["block"], p["frames"]) == (RATE, preview.PEAK_BLOCK, len(song))
    q = np.frombuffer(base64.b64decode(p["peaks"]), dtype=np.uint8)
    assert len(q) == -(-len(song) // preview.PEAK_BLOCK)
    want = np.abs(song).max(axis=1)[: preview.PEAK_BLOCK * 10].reshape(10, -1).max(axis=1)
    assert np.allclose(q[:10] / 255, want, atol=1 / 255 + 1e-6)
    assert len(r.content) < 20_000  # small: drawn before any audio downloads


def test_derived_files_need_a_signature_and_an_original(
    setup: tuple[TestClient, LocalFileStorage],
) -> None:
    client, storage = setup
    good = _url(storage, KEY + preview.PREVIEW_SUFFIX)
    assert client.get(good.replace("sig=", "sig=0")).status_code == 403
    missing = _url(storage, "ws/a/master/none.flac" + preview.PREVIEW_SUFFIX)
    assert client.get(missing).status_code == 404


async def test_deleting_the_original_deletes_its_light_copies(
    setup: tuple[TestClient, LocalFileStorage],
) -> None:
    client, storage = setup
    client.get(_url(storage, KEY + preview.PEAKS_SUFFIX))
    assert await storage.exists(KEY + preview.PREVIEW_SUFFIX)
    await storage.delete(KEY)
    for k in (KEY, KEY + preview.PREVIEW_SUFFIX, KEY + preview.PEAKS_SUFFIX):
        assert not await storage.exists(k)


def test_source_key() -> None:
    assert preview.source_key("a/b.flac.preview.ogg") == "a/b.flac"
    assert preview.source_key("a/b.flac") is None
    assert preview.source_key(preview.PEAKS_SUFFIX) is None


def test_a_preview_that_cant_be_built_is_a_404_so_the_original_plays(
    setup: tuple[TestClient, LocalFileStorage], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review S-1: a build error (a full disk) must not be a 500 the Studio can't get past."""
    client, storage = setup

    def boom(_data: bytes) -> tuple[bytes, bytes]:
        raise OSError("no space left")

    monkeypatch.setattr(preview, "make", boom)
    assert client.get(_url(storage, KEY + preview.PREVIEW_SUFFIX)).status_code == 404
    assert client.get(_url(storage, KEY)).status_code == 200
