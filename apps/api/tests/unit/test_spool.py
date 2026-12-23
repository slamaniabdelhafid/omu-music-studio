"""Spool copies (D-060 item 15): removed automatically only when the stored file, re-hashed
from disk, equals the spool copy. Everything else keeps it."""

from __future__ import annotations

import hashlib
from pathlib import Path

from omu.services import spool


def landed(tmp_path: Path, data: bytes, job: str = "job1", name: str = "take.flac") -> Path:
    path = tmp_path / "spool" / job / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    spool.register(hashlib.sha256(data).hexdigest(), path)
    return path


def stored(tmp_path: Path, data: bytes, name: str = "stored.flac") -> Path:
    path = tmp_path / "storage" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_an_identical_stored_file_releases_the_spool_copy(tmp_path: Path) -> None:
    data = b"fLaC" + b"take one" * 100
    copy = landed(tmp_path, data)
    assert spool.release_if_stored(stored(tmp_path, data), hashlib.sha256(data).hexdigest())
    assert not copy.exists() and not copy.parent.exists()  # the emptied job folder goes too


def test_a_different_stored_file_keeps_the_spool_copy(tmp_path: Path) -> None:
    data = b"fLaC" + b"take two" * 100
    copy = landed(tmp_path, data)
    target = stored(tmp_path, b"fLaC" + b"bit rot!" * 100)
    assert not spool.release_if_stored(target, hashlib.sha256(data).hexdigest())
    assert copy.exists()


def test_a_missing_stored_file_keeps_the_spool_copy(tmp_path: Path) -> None:
    data = b"fLaC" + b"take three" * 100
    copy = landed(tmp_path, data)
    assert not spool.release_if_stored(tmp_path / "nowhere.flac", hashlib.sha256(data).hexdigest())
    assert copy.exists()


def test_a_changed_spool_copy_is_kept(tmp_path: Path) -> None:
    data = b"fLaC" + b"take four" * 100
    copy = landed(tmp_path, data)
    copy.write_bytes(b"changed on disk after landing")
    assert not spool.release_if_stored(stored(tmp_path, data), hashlib.sha256(data).hexdigest())
    assert copy.exists()


def test_other_files_in_the_job_folder_keep_it(tmp_path: Path) -> None:
    vocals, drums = b"fLaC vocals" * 50, b"fLaC drums" * 50
    first = landed(tmp_path, vocals, name="vocals.flac")
    second = landed(tmp_path, drums, name="drums.flac")
    spool.release_if_stored(stored(tmp_path, vocals, "v.flac"), hashlib.sha256(vocals).hexdigest())
    assert not first.exists() and second.exists() and second.parent.is_dir()


def test_audio_that_isnt_a_gpu_download_is_left_alone(tmp_path: Path) -> None:
    assert not spool.release_if_stored(stored(tmp_path, b"x"), hashlib.sha256(b"x").hexdigest())


def test_spool_size(tmp_path: Path) -> None:
    landed(tmp_path, b"a" * 10, job="j1")
    landed(tmp_path, b"b" * 5, job="j2")
    assert spool.spool_bytes(tmp_path / "spool") == 15
    assert spool.spool_bytes(tmp_path / "absent") == 0
