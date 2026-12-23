"""Model-independent rules for the direction and blueprint agents (D-052).

The first DeepSeek evaluation (D-051) found rule breaks no prompt fully prevents: user lyrics
dropped, lyrics invented for an instrumental, lengths off by up to 27%, tempo and key that
ignore the reference or sample, and invented artist references. Each rule here is either a
check (its problems go back to the model for one correction turn) or a fallback applied in
code, and every fallback is recorded in the stage output's `adjustments`.
"""

from __future__ import annotations

import re

from omu.pipeline.schemas import Blueprint, CreativeBrief

# --- Lyrics ------------------------------------------------------------------------------------

_TAG = re.compile(r"^\s*\[([^\]]+)\]\s*$")
VOCAL_KINDS = ("verse", "pre_chorus", "chorus", "bridge")


def _norm(text: str) -> str:
    return " ".join(text.split())


def lyric_lines(lyrics: str) -> list[str]:
    """The user's sung lines: non-empty, section tags like "[Chorus]" removed, normalized."""
    return [_norm(line) for line in lyrics.splitlines() if line.strip() and not _TAG.match(line)]


def missing_lyric_lines(blueprint: Blueprint, lyrics: str) -> list[str]:
    placed = _norm(" ".join(s.lyrics or "" for s in blueprint.sections))
    return [line for line in dict.fromkeys(lyric_lines(lyrics)) if line not in placed]


def lyrics_problems(blueprint: Blueprint, lyrics: str | None) -> list[str]:
    if not lyrics:
        return []
    missing = missing_lyric_lines(blueprint, lyrics)
    if not missing:
        return []
    total = len(dict.fromkeys(lyric_lines(lyrics)))
    shown = "; ".join(f'"{m}"' for m in missing[:4]) + (" ..." if len(missing) > 4 else "")
    return [
        f"{len(missing)} of the user's {total} lyric lines are missing from the sections' "
        f"`lyrics` fields: {shown}. Put every line of the user's lyrics, verbatim and in the "
        "same script, into the `lyrics` field of the vocal sections."
    ]


def _blocks(lyrics: str) -> list[tuple[str | None, str]]:
    """Split lyrics into (tag, text) blocks on "[Tag]" lines; untagged text has tag None."""
    blocks: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in lyrics.splitlines():
        m = _TAG.match(line)
        if m:
            blocks.append((m.group(1).strip().lower(), []))
        elif line.strip():
            blocks[-1][1].append(line.strip())
    return [(tag, "\n".join(lines)) for tag, lines in blocks if lines]


def _kind_of(tag: str | None) -> str | None:
    if tag is None:
        return None
    for word, kind in (
        ("pre", "pre_chorus"),
        ("chorus", "chorus"),
        ("hook", "chorus"),
        ("verse", "verse"),
        ("bridge", "bridge"),
    ):
        if word in tag:
            return kind
    return None


def place_lyrics(blueprint: Blueprint, lyrics: str) -> Blueprint:
    """Fallback when the model still dropped lyrics: replace the sections' lyrics with the
    user's, block by block. A tagged block goes to the first free section of its kind, an
    untagged one to the first free vocal section; a chorus block also fills every later
    chorus that has none (choruses repeat)."""
    sections = [s.model_copy(update={"lyrics": None}) for s in blueprint.sections]
    vocal = [i for i, s in enumerate(sections) if s.kind in VOCAL_KINDS] or list(
        range(len(sections))
    )
    chorus_text: str | None = None
    for tag, text in _blocks(lyrics):
        kind = _kind_of(tag)
        free = [i for i in vocal if sections[i].lyrics is None]
        same = [i for i in free if sections[i].kind == kind]
        target = (same or free or [vocal[-1]])[0]
        prev = sections[target].lyrics
        sections[target] = sections[target].model_copy(
            update={"lyrics": f"{prev}\n{text}" if prev else text}
        )
        if kind == "chorus" and chorus_text is None:
            chorus_text = text
    if chorus_text is not None:
        for i, s in enumerate(sections):
            if s.kind == "chorus" and s.lyrics is None:
                sections[i] = s.model_copy(update={"lyrics": chorus_text})
    return blueprint.model_copy(update={"sections": sections})


def strip_lyrics(blueprint: Blueprint) -> tuple[Blueprint, int]:
    """Remove lyrics the model wrote when the user gave none. Returns the count removed."""
    count = sum(1 for s in blueprint.sections if s.lyrics)
    if not count:
        return blueprint, 0
    sections = [s.model_copy(update={"lyrics": None}) for s in blueprint.sections]
    return blueprint.model_copy(update={"sections": sections}), count


# --- Duration ----------------------------------------------------------------------------------

MIN_SECTION_S = 4.0  # never shrink a section below this (unless it already was)
MAX_SECTION_S = 180.0  # Section.duration_s's own upper bound


def rescale_durations(
    blueprint: Blueprint, target_s: float, tolerance: float = 0.05
) -> tuple[Blueprint, str | None]:
    """Scale section lengths so they sum to within `tolerance` of the target. Sections are
    scaled proportionally; one that would drop below MIN_SECTION_S is held there and the
    others absorb the difference. Lengths are rounded to 0.5 s."""
    durations = [s.duration_s for s in blueprint.sections]
    total = sum(durations)
    if abs(total - target_s) <= tolerance * target_s:
        return blueprint, None
    floors = [min(d, MIN_SECTION_S) for d in durations]
    new = list(durations)
    for _ in range(8):
        error = target_s - sum(new)
        if abs(error) < 0.25:
            break
        room = [i for i, d in enumerate(new) if (d > floors[i] if error < 0 else d < MAX_SECTION_S)]
        if not room:
            break  # every section is at its bound; the note below records what was reached
        base = sum(new[i] for i in room)
        for i in room:
            new[i] = min(MAX_SECTION_S, max(floors[i], new[i] + error * new[i] / base))
    new = [max(floors[i], round(d * 2) / 2) for i, d in enumerate(new)]
    sections = [
        s.model_copy(update={"duration_s": d}) for s, d in zip(blueprint.sections, new, strict=True)
    ]
    note = f"section lengths rescaled from {total:g} s to {sum(new):g} s (target {target_s:g} s)"
    return blueprint.model_copy(update={"sections": sections}), note


# --- Tempo and key fidelity ----------------------------------------------------------------------

_PITCH = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
_KEY = re.compile(r"^\s*([A-Ga-g])\s*([#♯b♭]?)\s*(.*)$")


def parse_key(text: str | None) -> tuple[int, str] | None:
    """("E minor" | "Em" | "e min" | "F# major (...)") -> (pitch class, mode)."""
    if not text:
        return None
    m = _KEY.match(text)
    if not m:
        return None
    pc = (_PITCH[m.group(1).lower()] + {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(m.group(2), 0)) % 12
    rest = re.split(r"[(,/;]", m.group(3), maxsplit=1)[0].strip().lower()
    word = rest.split()[0] if rest else ""
    if word in ("", "maj", "major", "ionian"):
        return pc, "major"
    if word in ("m", "min", "minor", "aeolian") or word.startswith("min"):
        return pc, "minor"
    return pc, word


_TEMPO_WORDS = re.compile(
    r"\b(\d{2,3}\s*bpm|bpm|tempo|faster|slower|speed (it )?up|slow (it )?down|half[- ]?time|"
    r"double[- ]?time)\b",
    re.I,
)
_KEY_WORDS = re.compile(
    r"\b(key|transpose|[A-G][#b]?\s*(major|minor|maj|min)|in [A-G][#b]?m)\b", re.I
)


def user_sets_tempo(text: str) -> bool:
    return bool(_TEMPO_WORDS.search(text))


def user_sets_key(text: str) -> bool:
    return bool(_KEY_WORDS.search(text))


def _sample_tempos(bpm: float) -> list[int]:
    return [round(bpm), round(bpm / 2), round(bpm * 2)]


def fidelity_problems(
    blueprint: Blueprint,
    *,
    reference_bpm: float | None,
    reference_key: str | None,
    sample_bpm: float | None,
    user_text: str,
) -> list[str]:
    problems: list[str] = []
    tempo_free = user_sets_tempo(user_text)
    if reference_bpm and not tempo_free and abs(blueprint.bpm - reference_bpm) > 1:
        problems.append(
            f"bpm is {blueprint.bpm}, but the reference track is {reference_bpm:g} BPM and the "
            f"user did not ask for a different tempo. Use bpm {round(reference_bpm)}."
        )
    ref_key = parse_key(reference_key)
    if ref_key and not user_sets_key(user_text) and parse_key(blueprint.key) != ref_key:
        problems.append(
            f'key is "{blueprint.key}", but the reference track is in {reference_key} and the '
            f'user did not ask for a different key. Use key "{reference_key}".'
        )
    if sample_bpm and not tempo_free and not reference_bpm:
        allowed = _sample_tempos(sample_bpm)
        if min(abs(blueprint.bpm - t) for t in allowed) > 1:
            problems.append(
                f"bpm is {blueprint.bpm}, but the user's sample is {sample_bpm:g} BPM. Use "
                f"{allowed[0]} (or exactly half, {allowed[1]}, or double, {allowed[2]}) so the "
                "sample needs no time-stretching."
            )
    return problems


def enforce_fidelity(
    blueprint: Blueprint,
    *,
    reference_bpm: float | None,
    reference_key: str | None,
    sample_bpm: float | None,
    user_text: str,
) -> tuple[Blueprint, list[str]]:
    """Fallback after the correction turn: clamp tempo and key in code."""
    notes: list[str] = []
    update: dict[str, object] = {}
    tempo_free = user_sets_tempo(user_text)
    if reference_bpm and not tempo_free and abs(blueprint.bpm - reference_bpm) > 1:
        update["bpm"] = round(reference_bpm)
        notes.append(f"bpm set from {blueprint.bpm} to the reference's {round(reference_bpm)}")
    elif sample_bpm and not tempo_free and not reference_bpm:
        allowed = _sample_tempos(sample_bpm)
        if min(abs(blueprint.bpm - t) for t in allowed) > 1:
            nearest = min(allowed, key=lambda t: abs(blueprint.bpm - t))
            update["bpm"] = nearest
            notes.append(f"bpm set from {blueprint.bpm} to {nearest} to fit the sample")
    ref_key = parse_key(reference_key)
    if ref_key and not user_sets_key(user_text) and parse_key(blueprint.key) != ref_key:
        update["key"] = reference_key
        notes.append(f'key set from "{blueprint.key}" to the reference\'s "{reference_key}"')
    return (blueprint.model_copy(update=update) if update else blueprint), notes


# --- Invented artist references ------------------------------------------------------------------

# Double and typographic quotes (the look-alike characters are intended). The
# straight single quote is left out: it is also the apostrophe ("Iver's").
_QUOTES_OPEN = '"“‘'  # noqa: RUF001
_QUOTES_CLOSE = '"”’'  # noqa: RUF001
_QUOTED = re.compile(f"[{_QUOTES_OPEN}]([^{_QUOTES_CLOSE}]{{2,60}})[{_QUOTES_CLOSE}]")
_APOS = "'’"  # noqa: RUF001
_WORD = re.compile(f"[A-Za-zÀ-ÿ][\\w{_APOS}.-]*")


def invented_names(items: list[str], user_text: str) -> list[str]:
    """Names in `items` that the user never wrote: quoted titles, and capitalized words that
    aren't an item's first word, aren't acronyms (MPC, EDM) and don't appear in the user's
    text. A heuristic: it errs toward flagging, and a flag only costs one correction turn."""
    known = user_text.lower()
    found: list[str] = []
    for item in items:
        for m in _QUOTED.finditer(item):
            if m.group(1).lower() not in known:
                found.append(m.group(1))
        for i, m in enumerate(_WORD.finditer(item)):
            word = m.group(0).strip(_APOS + ".-")
            stem = re.split(f"[{_APOS}-]", word)[0]
            if i == 0 or not stem or not stem[0].isupper() or stem.isupper():
                continue
            if stem.lower() not in known:
                found.append(stem)
    return list(dict.fromkeys(found))


def reference_problems(brief: CreativeBrief, user_text: str) -> list[str]:
    names = invented_names(brief.references_to_honor, user_text)
    if not names:
        return []
    return [
        "references_to_honor names things the user never mentioned: "
        + ", ".join(names)
        + ". List only references from the user's own words or the reference analysis; do not "
        "add artists, songs, composers or albums. Describe the sound instead."
    ]


def drop_invented_references(brief: CreativeBrief, user_text: str) -> tuple[CreativeBrief, int]:
    kept = [r for r in brief.references_to_honor if not invented_names([r], user_text)]
    dropped = len(brief.references_to_honor) - len(kept)
    if not dropped:
        return brief, 0
    return brief.model_copy(update={"references_to_honor": kept}), dropped


# --- Style tags: no tempo, key or metre words (D-142) -------------------------------------------
# ACE-Step gets bpm, key and time signature as their own fields; the same facts in the caption can
# only agree with them or contradict them. Matched in each tag, removed, and the tag dropped if
# nothing musical is left.

_TAG_ACC = "(?:#|\u266f|b|\u266d)"  # sharp, flat
_TAG_BPM = re.compile(r"\b(\d{2,3})\s*-?\s*(?:bpm|beats\s+per\s+minute)\b", re.I)
_TAG_BPM_WORD = re.compile(r"\bbpm\b", re.I)
_TAG_KEY = re.compile(
    r"\b(?:(?i:in)\s+(?:(?i:the\s+key\s+of)\s+)?|(?i:key\s+of)\s+)?"
    r"[A-G]" + _TAG_ACC + r"?\s*(?i:major|minor|maj|min)\b"
)
_TAG_KEY_SHORT = re.compile(r"^[A-G]" + _TAG_ACC + r"?m$")  # a whole tag such as "Em" or "C#m"
_TAG_METRE = re.compile(
    r"(?:\b(?i:in)\s+)?\b\d{1,2}/\d{1,2}\b(?:\s+(?i:time))?|\b(?i:time\s+signature)\b"
)
_TAG_LEFTOVER = frozenset({"", "in", "key", "of", "the", "at", "with", "time", "-", ","})


def _clean_tag(tag: str) -> tuple[str, list[str]]:
    if _TAG_KEY_SHORT.match(tag.strip()):
        return "", [tag.strip()]
    removed: list[str] = []
    text = tag
    for pattern in (_TAG_BPM, _TAG_KEY, _TAG_METRE, _TAG_BPM_WORD):
        removed += [m.group(0).strip() for m in pattern.finditer(text)]
        text = pattern.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;-")
    if text.lower() in _TAG_LEFTOVER:
        text = ""
    return text, removed


def strip_tempo_key_tags(tags: list[str]) -> tuple[list[str], list[str]]:
    """(the tags without tempo/key/metre words, the words removed). Tags left empty are dropped."""
    kept: list[str] = []
    removed: list[str] = []
    for tag in tags:
        text, gone = _clean_tag(tag)
        removed += gone
        if text:
            kept.append(text)
    return kept, removed


def tempo_key_problems(blueprint: Blueprint) -> list[str]:
    _, removed = strip_tempo_key_tags(blueprint.style_tags)
    if not removed:
        return []
    return [
        "style_tags contain tempo, key or time-signature words: "
        + ", ".join(removed)
        + ". Put the tempo only in bpm, the key only in key and the metre only in "
        "time_signature; style_tags name genre, instruments, mood and voice."
    ]


def caption_bpm_conflicts(tags: list[str], bpm: int) -> list[str]:
    """A tempo written in the tags that isn't the plan's bpm (or exactly half or double it)."""
    out = []
    for tag in tags:
        for m in _TAG_BPM.finditer(tag):
            n = int(m.group(1))
            if min(abs(n - bpm), abs(n - 2 * bpm), abs(2 * n - bpm)) > 2:
                out.append(f"the style tags say {n} bpm")
    return out
