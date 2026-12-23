"""The caption ACE-Step gets, when the owner asks for a freer model (D-148, D-150).

- **Controlled** (the default): the blueprint's style tags, as before.
- **Free** (Auto mood): a short caption, only the genre, three instruments and the voice. No mood
  words, no production adjectives: the model chooses the feel.
- **Reference** (Inspire from my songs): only what was measured in the reference songs, in plain
  words (tempo, brightness, dynamics, bass, width, vocals, drums). No genre words from the planner.

Demucs gives four stems (vocals, drums, bass, other), so the stems can say "vocals" or
"instrumental", "prominent drums" or "sparse percussion", and "bass-heavy". They can't name
instruments: guitar, piano, synths and strings are all in "other".
"""

from __future__ import annotations

import io
import math
import re

from omu.pipeline.rules import strip_tempo_key_tags
from omu.pipeline.schemas import CreativeBrief, ReferenceAnalysis
from omu.providers.audio import AudioFeatures

FREE_CAPTION_MAX = 5
REFERENCE_CAPTION_MAX = 8
_PAREN = re.compile(r"\s*\([^)]*\)")


def _voice(vocal_style: str | None) -> str:
    if not vocal_style:
        return "instrumental"
    lowered = vocal_style.lower()
    if "female" in lowered or "woman" in lowered:
        return "female vocals"
    if "male" in lowered or "man " in lowered:
        return "male vocals"
    return "vocals"


def free_caption(brief: CreativeBrief) -> list[str]:
    """The genre, up to three instruments (without their notes in brackets) and the voice."""
    instruments = [_PAREN.sub("", i).strip() for i in brief.instrumentation]
    tags = [brief.genre.strip(), *[i for i in instruments if i][:3], _voice(brief.vocal_style)]
    tags, _ = strip_tempo_key_tags([t for t in tags if t])
    return tags[:FREE_CAPTION_MAX]


def traits_from(f: AudioFeatures, stems_db: dict[str, float]) -> list[str]:
    """Plain words from measurements only. Thresholds are first guesses: the A/B test (arm C)
    is where they get checked by ear."""
    out: list[str] = []
    if f.bpm:
        out.append("slow" if f.bpm < 90 else "mid-tempo" if f.bpm <= 115 else "upbeat")
    if f.spectral_centroid_hz is not None:
        if f.spectral_centroid_hz < 1500:
            out.append("dark")
        elif f.spectral_centroid_hz > 3000:
            out.append("bright")
    if f.crest_db is not None:
        if f.crest_db < 10:
            out.append("dense")
        elif f.crest_db > 16:
            out.append("dynamic")
    if f.band_db.get("low", -99.0) > -6:
        out.append("bass-heavy")
    if f.stereo_width is not None and f.stereo_width > 0.3:
        out.append("wide stereo")
    if stems_db:
        others = [v for k, v in stems_db.items() if k != "vocals"]
        loudest = max(others) if others else -99.0
        if "vocals" in stems_db:
            out.append("vocals" if stems_db["vocals"] >= loudest - 15 else "instrumental")
        if "drums" in stems_db:
            rest = max((v for k, v in stems_db.items() if k not in ("drums",)), default=-99.0)
            if stems_db["drums"] >= rest - 6:
                out.append("prominent drums")
            elif stems_db["drums"] < rest - 20:
                out.append("sparse percussion")
    return out


def reference_caption(refs: list[ReferenceAnalysis], *, main: int) -> list[str]:
    """The main reference's traits first, then the others' new ones, at most eight."""
    if not refs:
        return []
    order = [refs[main], *[r for i, r in enumerate(refs) if i != main]]
    tags: list[str] = []
    for r in order:
        tags += [t for t in r.traits if t not in tags]
    return tags[:REFERENCE_CAPTION_MAX]


def stem_levels(stems: dict[str, bytes]) -> dict[str, float]:
    """Each stem's RMS level in dBFS (-99 for silence). CPU work: run it in a thread."""
    import numpy as np
    import soundfile as sf

    out = {}
    for name, data in stems.items():
        audio, _rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
        rms = float(np.sqrt(np.mean(audio**2))) if audio.size else 0.0
        out[name] = round(20 * math.log10(rms), 1) if rms > 0 else -99.0
    return out
