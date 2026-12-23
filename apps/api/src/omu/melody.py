"""Hum idea (OMU_CHANGES §8): a hummed or sung melody to a note list, and a plain preview.

Pitch is tracked with librosa's pYIN (ISC, already a dependency, D-054); frames are turned into
notes by rounding to the nearest semitone, smoothing out vibrato, and keeping runs that last long
enough to be a note. Nothing here generates music: the preview is the note list played back as
plain tones, so the owner can hear what OMU understood.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from omu.testaudio import NOTE_NAMES, Note, note_name, render_hum

SR = 22050
HOP = 256  # about 11.6 ms per frame at 22.05 kHz
MIN_NOTE_S = 0.09
FMIN_MIDI, FMAX_MIDI = 36, 84  # C2..C6: hummed and sung range


@dataclass(frozen=True)
class HeardNote:
    midi: int
    name: str
    start_s: float
    duration_s: float
    confidence: float  # mean voiced probability over the note

    def to_json(self) -> dict[str, float | int | str]:
        return asdict(self)


def track_notes(samples: np.ndarray, sr: int = SR) -> list[HeardNote]:
    """Notes in a mono recording, in order. Empty if nothing pitched is found."""
    import librosa  # lazily: it loads numba (D-061)

    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if len(samples) < sr * 0.2:
        return []
    f0, voiced, prob = librosa.pyin(
        samples.astype(np.float32),
        fmin=float(librosa.midi_to_hz(FMIN_MIDI)),
        fmax=float(librosa.midi_to_hz(FMAX_MIDI)),
        sr=sr,
        hop_length=HOP,
    )
    midi = np.where(voiced, librosa.hz_to_midi(np.nan_to_num(f0, nan=1.0)), np.nan)
    # Vibrato and scoops: a 5-frame median before rounding to the nearest semitone.
    smooth = np.copy(midi)
    for i in range(len(midi)):
        window = midi[max(0, i - 2) : i + 3]
        window = window[~np.isnan(window)]
        smooth[i] = np.median(window) if len(window) and not np.isnan(midi[i]) else np.nan
    frame_s = HOP / sr
    notes: list[HeardNote] = []
    start = None
    for i in range(len(smooth) + 1):
        current = smooth[i] if i < len(smooth) else np.nan
        same = (
            start is not None
            and not np.isnan(current)
            and round(current) == round(float(np.nanmedian(smooth[start:i])))
        )
        if start is not None and not same:
            duration = (i - start) * frame_s
            if duration >= MIN_NOTE_S:
                m = round(float(np.nanmedian(smooth[start:i])))
                notes.append(
                    HeardNote(
                        midi=m,
                        name=note_name(m),
                        start_s=round(start * frame_s, 3),
                        duration_s=round(duration, 3),
                        confidence=round(float(np.mean(prob[start:i])), 2),
                    )
                )
            start = None
        if start is None and not np.isnan(current):
            start = i
    return notes


def key_guess(notes: list[HeardNote]) -> str | None:
    """The major or minor key whose scale holds the most note time (a hint, not a measurement)."""
    if not notes:
        return None
    weight = np.zeros(12)
    for n in notes:
        weight[n.midi % 12] += n.duration_s
    major, minor = [0, 2, 4, 5, 7, 9, 11], [0, 2, 3, 5, 7, 8, 10]
    best = max(
        (
            (weight[[(t + s) % 12 for s in scale]].sum() + 0.5 * weight[t], t, mode)
            for t in range(12)
            for scale, mode in ((major, "major"), (minor, "minor"))
        ),
    )
    return f"{NOTE_NAMES[best[1]]} {best[2]}"


def preview(notes: list[HeardNote], sr: int = SR) -> np.ndarray:
    """The note list played back as plain tones (no vibrato): what OMU heard, not music."""
    return render_hum([Note(n.midi, n.start_s, n.duration_s) for n in notes], sr, vibrato_cents=0)
