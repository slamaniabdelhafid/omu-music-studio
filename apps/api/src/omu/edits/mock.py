"""Deterministic stand-in for the edit router's LLM (mock provider, D-077): keyword rules that
turn common requests into ops, so the engine runs end to end without a model. Like the other
mock responders, it is a development convenience and a sanity baseline, not the real router."""

from __future__ import annotations

import json
import re
from typing import Any

from omu.edits.router import EditRouting

CLARIFY = ("enhance", "better", "improve", "quality", "fix it", "nicer")
CREATIVE = (
    "mood",
    "darker",
    "happier",
    "genre",
    "new drums",
    "different drums",
    "new vocal",
    "another take",
    "new take",
    "structure",
    "add a bridge",
    "lyrics",
)
_RANGE = re.compile(r"from (\d+):(\d{2}) to (\d+):(\d{2})")
_SECONDS = re.compile(r"from (\d+(?:\.\d+)?) ?s(?:econds)? to (\d+(?:\.\d+)?) ?s")


def _section(prompt: str, title: str) -> str:
    """One block() section's body (the same format the other mock responders read)."""
    m = re.search(rf"### {re.escape(title)}\n```\n(.*?)\n```", prompt, re.S)
    return m.group(1) if m else ""


def _tracks(prompt: str) -> list[str]:
    try:
        value = json.loads(_section(prompt, "Tracks this version has") or "[]")
    except json.JSONDecodeError:
        return ["mix"]
    return [str(t) for t in value] if isinstance(value, list) else ["mix"]


def _target(text: str, tracks: list[str]) -> str:
    for word, track in (
        ("vocal", "vocal_user" if "vocal_user" in tracks else "vocal_guide"),
        ("voice", "vocal_guide"),
        ("drum", "drums"),
        ("bass", "bass"),
        ("sample", "sample"),
    ):
        if word in text:
            return track  # validate_ops refuses it if the version doesn't have it
    return "mix"


def _range(text: str) -> dict[str, float] | None:
    if m := _RANGE.search(text):
        a, b, c, d = (int(x) for x in m.groups())
        return {"start_s": a * 60 + b, "end_s": c * 60 + d}
    if m := _SECONDS.search(text):
        return {"start_s": float(m.group(1)), "end_s": float(m.group(2))}
    return None


def _ops(text: str, tracks: list[str]) -> list[dict[str, Any]]:
    track = _target(text, tracks)
    rng = _range(text)
    ops: list[dict[str, Any]] = []

    def add(op: dict[str, Any]) -> None:
        ops.append({"track": track, **op, **({"range": rng} if rng else {})})

    if "louder" in text or "turn up" in text:
        add({"op": "set_gain", "db": 3.0})
    if "quieter" in text or "softer" in text or "turn down" in text:
        add({"op": "set_gain", "db": -3.0})
    if "reverb" in text:
        add({"op": "add_effect", "effect": "reverb", "mix": 0.3, "size": 0.6})
    if "delay" in text or "echo" in text:
        add({"op": "add_effect", "effect": "delay", "time": "1/8", "feedback": 0.35, "mix": 0.25})
    if "warmer" in text:
        add(
            {
                "op": "eq",
                "bands": [
                    {"kind": "low_shelf", "freq_hz": 200, "gain_db": 2.0},
                    {"kind": "high_shelf", "freq_hz": 8000, "gain_db": -1.5},
                ],
            }
        )
    if "brighter" in text:
        add({"op": "eq", "bands": [{"kind": "high_shelf", "freq_hz": 8000, "gain_db": 2.0}]})
    if "punch" in text or "hit harder" in text:
        add({"op": "compress", "threshold_db": -18, "ratio": 4, "attack_ms": 5})
    if "left" in text:
        add({"op": "set_pan", "pan": -0.5})
    if "right" in text:
        add({"op": "set_pan", "pan": 0.5})
    if re.search(r"\bmute\b", text):
        add({"op": "mute", "muted": True})
    return ops


def edit_routing(prompt: str) -> EditRouting:
    text = _section(prompt, "Message from the owner").lower()
    ops = _ops(text, _tracks(prompt))
    creative = any(w in text for w in CREATIVE)
    if not ops and not creative:
        return EditRouting(
            kind="clarify",
            explanation="[mock] unclear",
            question=(
                "Do you mean a cleaner, louder master (a mix change, instant) or a new take "
                "(new audio on the GPU)?"
                if any(w in text for w in CLARIFY)
                else "Which track should change, and how?"
            ),
        )
    if ops and creative:
        return EditRouting(
            kind="both",
            explanation="[mock] a mix change and a creative change",
            ops=ops,
            creative_instruction=text,
        )
    if creative:
        return EditRouting(
            kind="creative_edit", explanation="[mock] needs new audio", creative_instruction=text
        )
    return EditRouting(kind="mix_edit", explanation="[mock] a mix change", ops=ops)
