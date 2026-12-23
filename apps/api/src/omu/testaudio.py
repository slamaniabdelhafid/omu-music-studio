"""Test audio generated in code (OMU_CHANGES §5-§8 work without real recordings, D-086).

Every value is known by construction, so analysis can be checked against the truth and its
error reported: a kick on every beat and a hi-hat on the off-beats at a given tempo, and triad
pads following a chord progression in a given key, section by section. Also a sung or hummed
melody (a pure tone with vibrato) on known notes. No audio from the internet, no samples:
nothing here comes from or imitates a real recording.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import soundfile as sf

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
MAJOR_STEPS = [0, 2, 4, 5, 7, 9, 11]
MINOR_STEPS = [0, 2, 3, 5, 7, 8, 10]


def midi_hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def note_name(midi: int) -> str:
    return f"{NOTE_NAMES[midi % 12]}{midi // 12 - 1}"


@dataclass(frozen=True)
class Section:
    name: str
    bars: int
    degrees: Sequence[int]  # scale degrees (1-7) of the chords, one per bar, repeated
    energy: float = 1.0  # 0..1: drums and pad level


@dataclass(frozen=True)
class SongSpec:
    bpm: float
    tonic: str  # "A"
    mode: str  # "minor" | "major"
    sections: Sequence[Section]
    beats_per_bar: int = 4

    @property
    def key(self) -> str:
        return f"{self.tonic} {self.mode}"

    @property
    def bar_s(self) -> float:
        return self.beats_per_bar * 60.0 / self.bpm

    def boundaries(self) -> list[float]:
        """Where each section starts, in seconds (the first is 0)."""
        out, at = [], 0.0
        for s in self.sections:
            out.append(at)
            at += s.bars * self.bar_s
        return out

    @property
    def duration_s(self) -> float:
        return sum(s.bars for s in self.sections) * self.bar_s


def _triad(tonic_midi: int, mode: str, degree: int) -> list[int]:
    steps = MAJOR_STEPS if mode == "major" else MINOR_STEPS
    idx = degree - 1
    return [tonic_midi + steps[(idx + k) % 7] + 12 * ((idx + k) // 7) for k in (0, 2, 4)]


def _kick(sr: int) -> np.ndarray:
    t = np.arange(int(0.15 * sr)) / sr
    return np.sin(2 * np.pi * (50 + 90 * np.exp(-30 * t)) * t) * np.exp(-18 * t)


def _hat(sr: int, rng: np.random.Generator) -> np.ndarray:
    t = np.arange(int(0.04 * sr)) / sr
    return rng.standard_normal(len(t)) * np.exp(-90 * t) * 0.25


def render_song(spec: SongSpec, sr: int = 22050, seed: int = 0) -> np.ndarray:
    """Mono float32 samples of the whole song."""
    rng = np.random.default_rng(seed)
    out = np.zeros(int(spec.duration_s * sr) + sr, dtype=np.float64)
    beat_s = 60.0 / spec.bpm
    kick, hat = _kick(sr), _hat(sr, rng)
    tonic_midi = 57 + (NOTE_NAMES.index(spec.tonic) - NOTE_NAMES.index("A")) % 12  # A3..G#4
    at = 0.0
    for section in spec.sections:
        for bar in range(section.bars):
            bar_start = at + bar * spec.bar_s
            for beat in range(spec.beats_per_bar):
                i = int((bar_start + beat * beat_s) * sr)
                out[i : i + len(kick)] += kick[: len(out) - i] * 0.8 * section.energy
                j = int((bar_start + (beat + 0.5) * beat_s) * sr)
                out[j : j + len(hat)] += hat[: len(out) - j] * section.energy
            degree = section.degrees[bar % len(section.degrees)]
            n = int(spec.bar_s * sr)
            t = np.arange(n) / sr
            env = np.minimum(1, t / 0.05) * np.minimum(1, (spec.bar_s - t) / 0.1)
            pad = sum(
                np.sin(2 * np.pi * midi_hz(m) * t) + 0.3 * np.sin(2 * np.pi * 2 * midi_hz(m) * t)
                for m in [tonic_midi - 12, *_triad(tonic_midi, spec.mode, degree)]
                if m >= 0
            )
            i = int(bar_start * sr)
            out[i : i + n] += pad * env * 0.08 * (0.5 + 0.5 * section.energy)
        at += section.bars * spec.bar_s
    out = out[: int(spec.duration_s * sr)]
    return (out / max(1e-9, float(np.max(np.abs(out)))) * 0.8).astype(np.float32)


@dataclass(frozen=True)
class Note:
    midi: int
    start_s: float
    duration_s: float


def render_hum(notes: Sequence[Note], sr: int = 22050, vibrato_cents: float = 20.0) -> np.ndarray:
    """A hummed line: a soft tone with two harmonics, vibrato and short gaps between notes."""
    end = max(n.start_s + n.duration_s for n in notes) + 0.3
    out = np.zeros(int(end * sr), dtype=np.float64)
    for n in notes:
        t = np.arange(int(n.duration_s * sr)) / sr
        cents = vibrato_cents * np.sin(2 * np.pi * 5.5 * t)
        f = midi_hz(n.midi) * 2 ** (cents / 1200)
        phase = 2 * np.pi * np.cumsum(f) / sr
        env = np.minimum(1, t / 0.04) * np.minimum(1, (n.duration_s - t) / 0.06)
        tone = np.sin(phase) + 0.35 * np.sin(2 * phase) + 0.15 * np.sin(3 * phase)
        i = int(n.start_s * sr)
        out[i : i + len(t)] += tone * env * 0.3
    return out.astype(np.float32)


def wav_bytes(samples: np.ndarray, sr: int = 22050) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, samples, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# A small fixed set used by the tests and the evaluation (tempo, key and structure known).
REFERENCE_SET = [
    SongSpec(
        92,
        "A",
        "minor",
        [
            Section("intro", 4, [1, 6], 0.4),
            Section("verse", 8, [1, 4, 5, 1], 0.7),
            Section("chorus", 8, [6, 3, 7, 1], 1.0),
        ],
    ),
    SongSpec(
        120,
        "C",
        "major",
        [
            Section("intro", 4, [1, 5], 0.4),
            Section("verse", 8, [1, 4, 5, 1], 0.7),
            Section("chorus", 8, [4, 5, 6, 4], 1.0),
        ],
    ),
    SongSpec(
        128,
        "F#",
        "minor",
        [
            Section("verse", 8, [1, 6, 3, 7], 0.7),
            Section("chorus", 8, [6, 7, 1, 1], 1.0),
            Section("outro", 4, [1, 1], 0.4),
        ],
    ),
    SongSpec(
        148,
        "E",
        "minor",
        [
            Section("intro", 8, [1, 1], 0.4),
            Section("verse", 8, [1, 7, 6, 7], 0.8),
            Section("chorus", 8, [6, 3, 7, 1], 1.0),
        ],
    ),
    SongSpec(
        100,
        "G",
        "major",
        [Section("verse", 8, [1, 5, 6, 4], 0.7), Section("chorus", 8, [4, 1, 5, 1], 1.0)],
    ),
    SongSpec(
        75,
        "D",
        "minor",
        [Section("verse", 6, [1, 4, 5, 1], 0.7), Section("chorus", 6, [6, 7, 1, 1], 1.0)],
    ),
]
