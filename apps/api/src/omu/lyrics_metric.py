"""Lyric accuracy (D-143): how much of the intended lyrics a transcript of the take contains.

Word error rate = (substitutions + deletions + insertions) / words in the intended lyrics, after
both texts are normalised the same way (case, punctuation, section tags and Arabic vowel marks
ignored). For scripts written without spaces between words (Chinese, Japanese, Thai, Lao, Khmer,
Myanmar, Tibetan) the same is counted per character. 0 means every word was heard; 1 or more means
nothing matched. Whisper makes its own mistakes, especially on sung audio, so this is evidence for
the critic, not a verdict on the take. Plain Python: no model, no dependency.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from omu.providers.acestep_prompt import strip_arabic_diacritics

_TAG_LINE = re.compile(r"\[[^\]]*\]")
# Scripts that don't separate words with spaces.
_NO_SPACE_RANGES = (
    (0x0E00, 0x0EFF),  # Thai, Lao
    (0x1000, 0x109F),  # Myanmar
    (0x1780, 0x17FF),  # Khmer
    (0x0F00, 0x0FFF),  # Tibetan
    (0x3040, 0x30FF),  # Hiragana, Katakana
    (0x3400, 0x4DBF),  # CJK extension A
    (0x4E00, 0x9FFF),  # CJK unified ideographs
)
_NO_SPACE = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in _NO_SPACE_RANGES) + "]")


@dataclass(frozen=True)
class LyricError:
    rate: float
    unit: Literal["word", "character"]
    reference_length: int  # words (or characters) in the intended lyrics


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = strip_arabic_diacritics(_TAG_LINE.sub(" ", text)).casefold()
    return "".join(
        " " if unicodedata.category(ch)[0] in "PSZC" and ch != "\n" else ch for ch in text
    )


def _no_space_script(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and sum(bool(_NO_SPACE.match(ch)) for ch in letters) > len(letters) / 2


def _edits(ref: list[str], hyp: list[str]) -> int:
    previous = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        current = [i]
        for j, h in enumerate(hyp, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (r != h)))
        previous = current
    return previous[-1]


def lyric_error(intended: str | None, transcript: str | None) -> LyricError | None:
    """None when there's nothing to compare: no intended lyrics, or no transcript at all."""
    if not intended or transcript is None:
        return None
    ref_text, hyp_text = _normalise(intended), _normalise(transcript)
    unit: Literal["word", "character"] = "character" if _no_space_script(ref_text) else "word"
    if unit == "character":
        ref, hyp = list("".join(ref_text.split())), list("".join(hyp_text.split()))
    else:
        ref, hyp = ref_text.split(), hyp_text.split()
    if not ref:
        return None
    return LyricError(round(_edits(ref, hyp) / len(ref), 3), unit, len(ref))


def intended_lyrics(sections: Iterable[dict[str, Any]], fallback: str | None) -> str | None:
    """The lyrics the plan asked for: the blueprint's section lyrics in order, else the user's."""
    sung = [str(s["lyrics"]) for s in sections if s.get("lyrics")]
    return "\n".join(sung) if sung else (fallback or None)
