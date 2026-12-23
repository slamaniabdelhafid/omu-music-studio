"""`python scripts/warmup.py` (D-102): warms the audio kernels on generated audio; reports failure
instead of crashing, so deploy.sh can treat it as a warning."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from omu import melody

_spec = importlib.util.spec_from_file_location(
    "warmup", Path(__file__).resolve().parents[2] / "scripts" / "warmup.py"
)
assert _spec is not None and _spec.loader is not None
warmup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(warmup)


def test_it_warms_up_and_says_what_it_heard(capsys: pytest.CaptureFixture[str]) -> None:
    assert warmup.main() == 0
    out = capsys.readouterr().out
    assert out.startswith("warm-up done in") and "heard C4 E4" in out


def test_a_failure_is_reported_not_raised(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("no numba")

    monkeypatch.setattr(melody, "track_notes", broken)
    assert warmup.main() == 1
    assert "warm-up failed: no numba" in capsys.readouterr().err
