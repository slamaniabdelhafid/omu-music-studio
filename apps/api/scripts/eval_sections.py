"""Section boundaries: the current method against simple alternatives, on songs generated in code
(D-086, D-092). Run: python -m uv run python scripts/eval_sections.py

Prints, per method, how many true boundaries were found within 2 s, how many found boundaries
are false, and the median and worst error. The 2026-10-21 results are in DECISIONS D-092."""

import librosa
import numpy as np

from omu.providers.dsp import ANALYSIS_SR, _for_analysis, _sections, decode
from omu.testaudio import REFERENCE_SET, Section, SongSpec, render_song, wav_bytes

SHORT = SongSpec(
    120,
    "C",
    "major",
    [Section("verse", 8, [1, 4, 5, 1], 0.7), Section("chorus", 8, [4, 5, 6, 4], 1.0)],
)
SONGS = [*REFERENCE_SET, SHORT]
HOP = 2048


def bounds_from_parts(parts):
    out = []
    for p in parts[1:]:
        m, s = p.split("(")[1].split("-")[0].split(":")
        out.append(int(m) * 60 + int(s))
    return out


def feats(mono, sr, which):
    chroma = librosa.feature.chroma_cqt(y=mono, sr=sr, hop_length=HOP)
    rows = [chroma]
    if "mfcc" in which:
        mf = librosa.feature.mfcc(y=mono, sr=sr, hop_length=HOP, n_mfcc=13)[1:]
        rows.append(mf)
    if "rms" in which:
        rows.append(librosa.feature.rms(y=mono, hop_length=HOP))
    n = min(r.shape[1] for r in rows)
    x = np.vstack(
        [
            (r[:, :n] - r[:, :n].mean(1, keepdims=True)) / (r[:, :n].std(1, keepdims=True) + 1e-9)
            for r in rows
        ]
    )
    return x


def smooth(x, frames):
    k = np.ones(frames) / frames
    return np.vstack([np.convolve(r, k, mode="same") for r in x])


def agglo(mono, sr, which, smooth_s):
    x = feats(mono, sr, which)
    if smooth_s:
        x = smooth(x, max(1, int(smooth_s * sr / HOP)))
    duration = len(mono) / sr
    k = int(min(8, max(2, round(duration / 25))))
    b = librosa.segment.agglomerative(x, k)
    return [float(t) for t in librosa.frames_to_time(b, sr=sr, hop_length=HOP)[1:]]


def novelty(mono, sr, which, kernel_s=8.0, smooth_s=1.0, min_gap_s=6.0):
    x = smooth(feats(mono, sr, which), max(1, int(smooth_s * sr / HOP)))
    x = x / (np.linalg.norm(x, axis=0, keepdims=True) + 1e-9)
    ssm = x.T @ x
    L = max(2, int(kernel_s * sr / HOP / 2))
    g = np.outer(np.hanning(2 * L), np.hanning(2 * L))
    sign = np.ones((2 * L, 2 * L))
    sign[:L, L:] = -1
    sign[L:, :L] = -1
    kern = g * sign
    n = ssm.shape[0]
    pad = np.pad(ssm, L, mode="edge")
    nov = np.array([np.sum(pad[i : i + 2 * L, i : i + 2 * L] * kern) for i in range(n)])
    nov = np.maximum(nov, 0)
    if nov.max() <= 0:
        return []
    nov /= nov.max()
    gap = int(min_gap_s * sr / HOP)
    peaks = []
    for i in np.argsort(-nov):
        if nov[i] < 0.3:
            break
        if all(abs(i - j) >= gap for j in peaks) and gap <= i <= n - gap:
            peaks.append(i)
    return (
        sorted(
            float(t)
            for t in librosa.frames_to_time(np.array(peaks, dtype=int), sr=sr, hop_length=HOP)
        )
        if peaks
        else []
    )


def score(found, truth, tol=2.0):
    hits = sum(any(abs(f - t) <= tol for f in found) for t in truth)
    err = [min((abs(f - t) for f in found), default=99) for t in truth]
    false = sum(not any(abs(f - t) <= tol for t in truth) for f in found)
    return hits, false, err


methods = {
    "current (chroma, k by length)": lambda m, sr: bounds_from_parts(_sections(m, sr)),
    "agglo chroma+mfcc+rms, smoothed 2 s": lambda m, sr: agglo(m, sr, ("mfcc", "rms"), 2.0),
    "novelty chroma": lambda m, sr: novelty(m, sr, ()),
    "novelty chroma+mfcc+rms": lambda m, sr: novelty(m, sr, ("mfcc", "rms")),
}
audio = [(s, _for_analysis(decode(wav_bytes(render_song(s))))) for s in SONGS]
for name, fn in methods.items():
    th = tf = tt = 0
    errs = []
    rows = []
    for spec, mono in audio:
        truth = spec.boundaries()[1:]
        found = fn(mono, ANALYSIS_SR)
        h, f, e = score(found, truth)
        th += h
        tf += f
        tt += len(truth)
        errs += e
        rows.append(
            f"{spec.bpm:g}/{spec.duration_s:.0f}s truth={[round(t, 1) for t in truth]} found={[round(x, 1) for x in found]}"
        )
    print(
        f"== {name}: hits {th}/{tt} within 2 s, false {tf}, median error {np.median(errs):.1f} s, worst {max(errs):.1f} s"
    )
    for r in rows:
        print("   ", r)
