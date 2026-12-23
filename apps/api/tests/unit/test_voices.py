"""Voice profiles for conversion (D-162): what a profile must have before it is ready."""

from __future__ import annotations

import io
import zipfile

import pytest

from omu.providers.audio_utils import synth_wav
from omu.services import voices


def zip_of(*names: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in names:
            z.writestr(n, b"x")
    return buf.getvalue()


def test_applio_needs_a_model_with_weights_and_index() -> None:
    voices.check_profile("applio", {}, zip_of("model.pth", "model.index"), None)
    with pytest.raises(voices.InvalidVoice, match="model"):
        voices.check_profile("applio", {}, None, None)
    with pytest.raises(voices.InvalidVoice, match="index"):
        voices.check_profile("applio", {}, zip_of("model.pth"), None)
    with pytest.raises(voices.InvalidVoice, match="zip"):
        voices.check_profile("applio", {}, b"not a zip", None)


def test_zero_shot_converters_need_a_clip_of_the_owner() -> None:
    clip = synth_wav(1, 5.0)
    voices.check_profile("seedvc", {}, None, clip)
    voices.check_profile("seedvc", {}, zip_of("model.pth"), clip)  # fine-tuned
    voices.check_profile("yingmusic", {}, None, clip)
    with pytest.raises(voices.InvalidVoice, match="clip"):
        voices.check_profile("yingmusic", {}, None, None)
    with pytest.raises(voices.InvalidVoice, match="seconds"):
        voices.check_profile("seedvc", {}, None, synth_wav(1, 1.0))
    with pytest.raises(voices.InvalidVoice, match="audio"):
        voices.check_profile("seedvc", {}, None, b"RIFF nonsense")


def test_only_known_converters_and_settings() -> None:
    with pytest.raises(voices.InvalidVoice, match="converter"):
        voices.check_profile("rvc-of-a-famous-singer", {}, zip_of("model.pth"), None)
    with pytest.raises(voices.InvalidVoice, match="setting"):
        voices.check_profile("applio", {"shell": "rm"}, zip_of("model.pth", "model.index"), None)
    with pytest.raises(voices.InvalidVoice, match="number"):
        voices.check_profile("applio", {"pitch": "up"}, zip_of("model.pth", "model.index"), None)


# --- scripts/voice.py: where the trained model is kept (never the working folder) -------------

import importlib.util  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "voice.py"
_spec = importlib.util.spec_from_file_location("voice_script", _SCRIPT)
assert _spec and _spec.loader
voice_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(voice_script)


def test_the_trained_model_is_kept_under_data_never_in_git() -> None:
    keep = voice_script.default_keep("My voice / v2")
    root = _SCRIPT.parents[3]
    assert keep == root / "data" / "voice-models" / "My-voice---v2.zip"
    names = [keep.relative_to(root).as_posix(), "apps/api/voice_model.zip", "model.index"]
    git = shutil.which("git")
    assert git is not None
    for name in names:
        out = subprocess.run(  # noqa: S603
            [git, "check-ignore", "-q", name], cwd=root, check=False, capture_output=True, text=True
        )
        assert out.returncode == 0, (name, out.stderr)  # ignored


def test_the_owners_recordings_are_never_in_git() -> None:
    """The recordings, their converted and prepared copies, and a phone memo saved anywhere else
    (2026-12-11: the owner's first takes were .m4a voice memos)."""
    root = _SCRIPT.parents[3]
    names = [
        "data/voice/raw/1.m4a",
        "data/voice/converted/sing_xx_01.wav",
        "data/voice/prepared/manifest.csv",
        "data/voice/prepared/clips/sing_xx_01.wav",
        "data/voice-recordings/sing_xx_02.wav",
        "apps/api/memo.m4a",
        "take.aac",
        "take.ogg",
        "take.opus",
    ]
    git = shutil.which("git")
    assert git is not None
    for name in names:
        out = subprocess.run(  # noqa: S603
            [git, "check-ignore", "-q", name], cwd=root, check=False, capture_output=True, text=True
        )
        assert out.returncode == 0, (name, out.stderr)  # ignored


def test_the_kept_model_is_private(tmp_path: Path) -> None:
    path = tmp_path / "voice-models" / "v.zip"
    voice_script.write_private(path, b"model")
    assert path.read_bytes() == b"model"
    if sys.platform != "win32":  # POSIX modes only
        assert os.stat(path).st_mode & 0o777 == 0o600
        assert os.stat(path.parent).st_mode & 0o777 == 0o700


def test_voice_bench_status_reads_the_lock_shared_with_gpu_bench(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D-173: one GPU, one bench: `voice.py bench --status` sees a `gpu.py bench` too."""
    import argparse
    import asyncio

    from omu.services import bench_runner

    monkeypatch.setattr(voice_script, "REPO", tmp_path)
    lock = tmp_path / "data" / "bench.lock"
    bench_runner.acquire(lock, pid=os.getpid(), command="gpu.py bench ab.json", log=tmp_path / "l")
    args = argparse.Namespace(status=True, plan=None)
    assert asyncio.run(voice_script.cmd_bench(args)) == 0
    out = capsys.readouterr().out
    assert f"Running: pid {os.getpid()}" in out and "gpu.py bench ab.json" in out
