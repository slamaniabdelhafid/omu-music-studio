"""How a blueprint becomes ACE-Step's lyrics field (D-142).

ACE-Step 1.5 reads structure from tags in the lyrics. Its musician's guide (docs/en/
ace_step_musicians_guide.md at the pinned commit ca1e85f) lists the standard tags [Intro],
[Verse], [Pre-Chorus], [Chorus], [Bridge], [Instrumental] and [Outro], and allows one short
descriptor such as [Chorus - anthemic]. The blueprint's section names are free text ("Mandole solo
bridge", "Final chorus + outro"), so they never become tags: the section's kind does. The user's
lyrics travel verbatim; every section is listed in order, so the model also sees the instrumental
parts of the plan.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

_TAG_LINE = re.compile(r"^\s*\[[^\]]*\]\s*$")
STANDARD_TAGS = ("Intro", "Verse", "Pre-Chorus", "Chorus", "Bridge", "Instrumental", "Outro")

_KINDS = {
    "intro": "Intro",
    "verse": "Verse",
    "pre_chorus": "Pre-Chorus",
    "prechorus": "Pre-Chorus",
    "chorus": "Chorus",
    "hook": "Chorus",
    "refrain": "Chorus",
    "bridge": "Bridge",
    "outro": "Outro",
    "instrumental": "Instrumental",
    "interlude": "Instrumental",
}
# Kinds with no standard tag of their own: (the tag when the section is sung, the descriptor).
_FOLDED = {
    "drop": ("Chorus", "drop"),
    "breakdown": ("Bridge", "breakdown"),
    "solo": ("Verse", "solo"),
}
# A section with no usable kind: the first keyword found in its name decides.
_NAME_WORDS = (
    ("pre-chorus", "pre_chorus"),
    ("pre chorus", "pre_chorus"),
    ("prechorus", "pre_chorus"),
    ("chorus", "chorus"),
    ("hook", "hook"),
    ("refrain", "refrain"),
    ("verse", "verse"),
    ("bridge", "bridge"),
    ("intro", "intro"),
    ("outro", "outro"),
    ("drop", "drop"),
    ("breakdown", "breakdown"),
    ("solo", "solo"),
    ("interlude", "interlude"),
    ("instrumental", "instrumental"),
)


def _kind(kind: str, name: str) -> str | None:
    k = (kind or "").strip().lower().replace("-", "_").replace(" ", "_")
    if k in _KINDS or k in _FOLDED:
        return k
    lowered = (name or "").lower()
    return next((key for word, key in _NAME_WORDS if word in lowered), None)


def section_tag(kind: str, name: str, *, has_lyrics: bool) -> str:
    """The tag text (without brackets) for one blueprint section."""
    k = _kind(kind, name)
    if k in _FOLDED:
        sung, word = _FOLDED[k]
        return f"{sung if has_lyrics else 'Instrumental'} - {word}"
    tag = _KINDS.get(k or "") or ("Verse" if has_lyrics else "Instrumental")
    if tag == "Instrumental" and has_lyrics:
        return "Verse"
    return tag


def acestep_lyrics(structure: Iterable[dict[str, Any]], fallback: str | None) -> str:
    """ACE-Step's lyrics field from the blueprint's sections. Without any sung section: the user's
    own text if there is one, else [Instrumental]."""
    sections = list(structure)
    if not any(s.get("lyrics") for s in sections):
        return fallback or "[Instrumental]"
    blocks = []
    for s in sections:
        # The user's own tag lines ("[Verse 1]") give way to the standard tag; the words stay.
        lines = str(s.get("lyrics") or "").split("\n")
        lyrics = "\n".join(ln for ln in lines if not _TAG_LINE.match(ln)).strip("\n") or None
        tag = section_tag(
            str(s.get("kind") or ""), str(s.get("name") or ""), has_lyrics=bool(lyrics)
        )
        blocks.append(f"[{tag}]" + (f"\n{lyrics}" if lyrics else ""))
    return "\n\n".join(blocks)


# ACE-Step accepts these numerators (acestep/constants.py VALID_TIME_SIGNATURES at ca1e85f).
VALID_TIME_SIGNATURES = ("2", "3", "4", "6")


def time_signature_param(time_signature: str | None) -> str:
    """ "3/4" -> "3", as ACE-Step expects; anything it doesn't accept -> "4"."""
    top = (time_signature or "").split("/")[0].strip()
    return top if top in VALID_TIME_SIGNATURES else "4"


# Arabic vowel and recitation marks (tashkeel): harakat, tanwin, shadda, sukun, the dagger alif and
# the Quranic annotation signs. Letters, hamza forms and punctuation are kept.
_TASHKEEL_RANGES = (
    (0x0610, 0x061A),
    (0x064B, 0x065F),
    (0x0670, 0x0670),
    (0x06D6, 0x06DC),
    (0x06DF, 0x06E4),
    (0x06E7, 0x06E8),
    (0x06EA, 0x06ED),
)
_TASHKEEL = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in _TASHKEEL_RANGES) + "]")


def strip_arabic_diacritics(text: str) -> str:
    """Fully vocalised Arabic without its vowel marks (D-142, ACESTEP_STRIP_ARABIC_DIACRITICS).
    Based on a community report that ACE-Step mangles fully vocalised lyrics: UNVERIFIED."""
    return _TASHKEEL.sub("", text)
