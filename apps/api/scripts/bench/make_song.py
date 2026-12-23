"""A music-like test song (D-127): drums, bass, chords and a lead, in stereo, mastered near 0 dBFS.

Used by the Studio's load and playback measurements and audio tests. It is synthesized here (no
copyrighted recording is needed) but has what matters for those checks: a full-band, dense,
loud mix at a real song's length, rate and bit depth, so file sizes, decode times, summing and
clipping behave as they do with a song from ACE-Step.

    python -m uv run python scripts/bench/make_song.py OUT.wav [--seconds 130] [--rate 48000]
"""

from __future__ import annotations

import argparse

import numpy as np
import soundfile as sf


def song(seconds: float = 130.0, rate: int = 48000, bpm: float = 96.0, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    beat = 60.0 / bpm
    out = np.zeros((n, 2))

    def place(sig: np.ndarray, at: float, pan: float = 0.0) -> None:
        i = int(at * rate)
        if i >= n:
            return
        sig = sig[: n - i]
        out[i : i + len(sig), 0] += sig * (1 - max(0.0, pan))
        out[i : i + len(sig), 1] += sig * (1 + min(0.0, pan))

    k = np.arange(int(0.35 * rate)) / rate
    kick = np.sin(2 * np.pi * (50 + 90 * np.exp(-k * 25)) * k) * np.exp(-k * 9)
    s = np.arange(int(0.2 * rate)) / rate
    snare = (
        rng.standard_normal(len(s)) * np.exp(-s * 22) * 0.5
        + np.sin(2 * np.pi * 190 * s) * np.exp(-s * 30) * 0.4
    )
    h = np.arange(int(0.05 * rate)) / rate
    hat = np.diff(rng.standard_normal(len(h) + 1)) * np.exp(-h * 90) * 0.12

    roots = [45, 41, 48, 43]  # A2 F2 C3 G2: Am F C G
    bars = int(seconds / (4 * beat)) + 1
    for bar in range(bars):
        b0 = bar * 4 * beat
        root = roots[bar % 4]
        for q in range(4):
            place(kick * 0.9, b0 + q * beat)
            if q in (1, 3):
                place(snare, b0 + q * beat, pan=0.1)
            for e in range(2):
                place(hat, b0 + q * beat + e * beat / 2, pan=-0.4)
        # bass: eighth notes on the root
        f = 440 * 2 ** ((root - 69) / 12)
        bl = np.arange(int(beat / 2 * rate)) / rate
        note = np.tanh(2.5 * np.sin(2 * np.pi * f * bl)) * np.exp(-bl * 3) * 0.35
        for e in range(8):
            place(note, b0 + e * beat / 2)
        # pad chord (root, third, fifth an octave up), one per bar
        third = 3 if bar % 4 in (0,) else 4
        cl = np.arange(int(4 * beat * rate)) / rate
        chord = sum(
            np.sin(2 * np.pi * 440 * 2 ** ((root + 12 + iv - 69) / 12) * cl + iv)
            for iv in (0, third, 7)
        )
        env = np.minimum(1, cl / 0.3) * np.minimum(1, (cl[-1] - cl) / 0.3)
        place(chord * env * 0.08, b0, pan=0.3)
        place(chord * env * 0.08, b0 + 0.012, pan=-0.3)
        # lead: a simple pentatonic line on eighths in the second half of each 8 bars
        if (bar // 4) % 2 == 1:
            scale = [0, 3, 5, 7, 10, 12]
            for e in range(8):
                m = 69 + scale[int(rng.integers(len(scale)))]
                fl = 440 * 2 ** ((m - 69) / 12)
                ll = np.arange(int(beat / 2 * rate)) / rate
                place(
                    np.sin(2 * np.pi * fl * ll) * np.exp(-ll * 4) * 0.15,
                    b0 + e * beat / 2,
                    pan=-0.15,
                )

    # "master": soft-clip and normalize to -1 dBFS, like a loud finished song
    out = np.tanh(out * 1.6)
    out *= 10 ** (-1 / 20) / np.abs(out).max()
    fade = np.minimum(1, np.minimum(t / 0.05, (t[-1] - t) / 1.0))
    return out * fade[:, None]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("out")
    ap.add_argument("--seconds", type=float, default=130.0)
    ap.add_argument("--rate", type=int, default=48000)
    ap.add_argument("--subtype", default="PCM_24")
    a = ap.parse_args()
    sf.write(a.out, song(a.seconds, a.rate), a.rate, subtype=a.subtype)
    print(f"wrote {a.out}")
