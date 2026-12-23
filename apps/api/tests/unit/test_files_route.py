"""The signed /files route: Range requests so players can seek, and named downloads (D-114)."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omu.api.routes import files
from omu.api.routes.files import download_name
from omu.providers.storage import LocalFileStorage

KEY = "ws/a/takes/take-1.flac"
DATA = bytes(range(256)) * 4  # 1024 bytes


@pytest.fixture
def setup(tmp_path: Path) -> tuple[TestClient, LocalFileStorage]:
    storage = LocalFileStorage(tmp_path, "s" * 40, "http://t")
    path = storage.path_of(KEY)
    path.parent.mkdir(parents=True)
    path.write_bytes(DATA)
    app = FastAPI()
    app.include_router(files.router)
    app.state.providers = SimpleNamespace(storage=storage)
    return TestClient(app), storage


def _url(storage: LocalFileStorage, key: str = KEY) -> str:
    parts = urlsplit(storage.signed_download_url(key))
    return f"{parts.path}?{parts.query}"


def test_full_file_says_ranges_are_accepted(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    r = client.get(_url(storage))
    assert r.status_code == 200
    assert r.headers["accept-ranges"] == "bytes"
    assert r.content == DATA
    assert "content-disposition" not in r.headers


def test_a_byte_range_is_partial_content(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    r = client.get(_url(storage), headers={"Range": "bytes=0-99"})
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 0-99/{len(DATA)}"
    assert r.content == DATA[:100]


def test_an_open_range_runs_to_the_end(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    r = client.get(_url(storage), headers={"Range": "bytes=1000-"})
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 1000-1023/{len(DATA)}"
    assert r.content == DATA[1000:]


def test_a_range_past_the_end_is_refused(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    r = client.get(_url(storage), headers={"Range": "bytes=5000-6000"})
    assert r.status_code == 416


def test_the_signature_is_still_required(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    good = _url(storage)
    assert client.get(good[:-4] + "0000").status_code == 403
    expired = int(time.time()) - 10
    sig = storage._mac("GET", KEY, expired)
    assert client.get(f"/files/{KEY}?exp={expired}&sig={sig}").status_code == 403
    # Asking for a download doesn't change who may read the file.
    assert client.get(good[:-4] + "0000" + "&dl=x").status_code == 403


def test_a_missing_file_is_404(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    assert client.get(_url(storage, "ws/a/takes/none.flac")).status_code == 404


def test_dl_makes_it_a_named_attachment(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    r = client.get(_url(storage) + "&dl=Luna%20en%20la%20Playa%2C%20take%202")
    assert r.status_code == 200
    disposition = r.headers["content-disposition"]
    assert disposition.startswith("attachment")
    # Browsers decode RFC 5987's filename*=utf-8''... form.
    assert unquote(disposition.split("''", 1)[1]) == "Luna en la Playa, take 2.flac"
    assert r.content == DATA


def test_dl_still_answers_ranges(setup: tuple[TestClient, LocalFileStorage]) -> None:
    client, storage = setup
    r = client.get(_url(storage) + "&dl=song", headers={"Range": "bytes=10-19"})
    assert r.status_code == 206
    assert r.content == DATA[10:20]


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("Luna en la Playa, take 2", "Luna en la Playa, take 2.flac"),
        ('../../etc/"passwd"\r\nX-Evil: 1', "etcpasswdX-Evil 1.flac"),
        ("already.flac", "already.flac"),
        ("   ", "take-1.flac"),
        ("Pluie en ville — v1", "Pluie en ville  v1.flac"),
        ("ليلة في وهران", "ليلة في وهران.flac"),
    ],
)
def test_download_names_are_safe(requested: str, expected: str) -> None:
    name = download_name(requested, KEY)
    assert name == expected
    assert not any(c in name for c in '"/\\\r\n')


def test_download_names_are_capped() -> None:
    assert len(download_name("a" * 500, KEY)) == 120 + len(".flac")
