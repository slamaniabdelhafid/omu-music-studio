"""The piece of a reference track OMU sends ACE-Step as `reference_audio`: with
ACESTEP_USE_REFERENCE_AUDIO (D-145, off by default), or for a song in Inspire mode (D-150).

ACE-Step at the pinned commit ca1e85f resamples a reference to 48 kHz and conditions on 30 s made of
three 10 s pieces (front, middle and back, at random offsets), repeating a clip shorter than 30 s
(`acestep/core/generation/handler/io_audio.py` `process_reference_audio`). So OMU sends at most
30 s.

Which 30 s (D-150): the loudest window, measured as RMS. With the analyzer's timed parts ("part N
(m:ss-m:ss)"), the windows start where a part starts, so the excerpt begins on a section boundary;
without them, every 5 s. The loudest part of a song is usually its chorus or hook: the part that
carries its sound. Ties go to the earliest. Cut here, on the server, as 16-bit FLAC.
"""

from __future__ import annotations

import io
import re
from typing import Any

MAX_EXCERPT_S = 30.0
_PART = re.compile(r"\((\d+):(\d{2})-(\d+):(\d{2})\)")


def _parts(sections: list[str]) -> list[tuple[float, float]]:
    out = []
    for text in sections:
        if m := _PART.search(text):
            a, b, c, d = (int(x) for x in m.groups())
            start, end = a * 60 + b, c * 60 + d
            if end > start:
                out.append((float(start), float(end)))
    return out


def choose_window(sections: list[str], *, duration_s: float) -> tuple[float, float]:
    """(start, end) in seconds, at most MAX_EXCERPT_S long and inside the track."""
    parts = _parts(sections)
    if parts:
        start, end = max(parts, key=lambda p: (p[1] - p[0], -p[0]))
        end = min(end, duration_s)
        return start, round(min(end, start + MAX_EXCERPT_S), 3)
    length = min(MAX_EXCERPT_S, duration_s)
    start = max((duration_s - length) / 2, 0.0)
    return round(start, 3), round(start + length, 3)


GRID_S = 5.0


def _loudest(audio: Any, rate: int, sections: list[str]) -> tuple[float, float]:
    import numpy as np

    duration = len(audio) / rate
    length = min(MAX_EXCERPT_S, duration)
    last = max(duration - length, 0.0)
    starts = sorted({min(a, last) for a, _b in _parts(sections)})
    if not starts:
        starts = [i * GRID_S for i in range(int(last // GRID_S) + 1)]
    mono = audio.mean(axis=1) if audio.ndim == 2 else audio
    energy = np.concatenate([[0.0], np.cumsum(mono.astype(np.float64) ** 2)])
    n = round(length * rate)

    def rms(start: float) -> float:
        a = round(start * rate)
        b = min(a + n, len(mono))
        return float((energy[b] - energy[a]) / max(b - a, 1))

    best = max(starts, key=lambda st: (rms(st), -st))
    return round(best, 3), round(best + length, 3)


def best_window(data: bytes, sections: list[str]) -> tuple[float, float]:
    """(start, end) in seconds of the loudest window of at most MAX_EXCERPT_S."""
    import soundfile as sf

    audio, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    return _loudest(audio, rate, sections)


def reference_excerpt(data: bytes, sections: list[str]) -> bytes:
    """The excerpt as FLAC bytes. CPU work: run it in a thread."""
    import soundfile as sf

    audio, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
    start, end = _loudest(audio, rate, sections)
    piece = audio[round(start * rate) : round(end * rate)]
    buf = io.BytesIO()
    sf.write(buf, piece, rate, format="FLAC", subtype="PCM_16")
    return buf.getvalue()
