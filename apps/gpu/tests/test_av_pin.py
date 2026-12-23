"""av must stay below 19 while faster-whisper passes av.open(metadata_errors=...) (D-112).

The lock check runs everywhere (CI installs omu-gpu without the gpu extra). The decode check
runs only where faster-whisper is installed: on the GPU host, or locally with
`uv run --with faster-whisper==1.2.1 --with "av<19" pytest tests/test_av_pin.py`.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

LOCK = Path(__file__).resolve().parents[1] / "uv.lock"


def _locked_versions() -> dict[str, str]:
    data = tomllib.loads(LOCK.read_text(encoding="utf-8"))
    return {p["name"]: p["version"] for p in data["package"] if "version" in p}


def test_the_lock_keeps_av_below_19_for_faster_whisper() -> None:
    versions = _locked_versions()
    assert versions["faster-whisper"].startswith("1.2."), "re-check D-112 for a new faster-whisper"
    assert int(versions["av"].split(".")[0]) < 19


def test_faster_whisper_decodes_audio(tmp_path: Path) -> None:
    pytest.importorskip("faster_whisper")
    import numpy as np
    import soundfile as sf
    from faster_whisper.audio import decode_audio

    path = tmp_path / "one-second.wav"
    sf.write(path, np.zeros(16000, dtype="float32"), 16000)
    # The exact call that failed on the pod with av 19 (TypeError on metadata_errors).
    assert decode_audio(str(path)).shape == (16000,)
