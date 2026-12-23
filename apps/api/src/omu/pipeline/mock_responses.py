"""Canned, deterministic LLM responses for MockLLM (development and tests only).

Responders get the rendered prompt and return a schema instance. They vary output with a
hash of the prompt so different requests produce different (but repeatable) plans, and they
read a few structural markers the agents emit ("### Candidate N", "Stem: name") so counts
line up. Nothing here runs when LLM_PROVIDER is real.
"""

from __future__ import annotations

import hashlib
import re

from pydantic import BaseModel

from omu.db.models.enums import Stage
from omu.pipeline.schemas import (
    Blueprint,
    BusCompression,
    CandidateScore,
    CreativeBrief,
    CriticOutput,
    EqMove,
    MasterPlan,
    MixPlan,
    RegenerationPlan,
    SamplePlacement,
    Section,
)
from omu.providers.llm import MockResponder

_GENRES = ["synthwave", "lo-fi hip hop", "indie pop", "trap", "neo-soul", "house", "folk"]


def _h(prompt: str) -> int:
    return int.from_bytes(hashlib.sha256(prompt.encode()).digest()[:4], "big")


def _user_section(prompt: str, title: str) -> str:
    m = re.search(rf"### {re.escape(title)}\n```\n(.*?)\n```", prompt, re.S)
    return m.group(1) if m else ""


def brief(prompt: str) -> CreativeBrief:
    h = _h(_user_section(prompt, "User request") or prompt)
    has_lyrics = bool(_user_section(prompt, "Lyrics"))
    tempo = 70 + h % 70
    return CreativeBrief(
        genre=_GENRES[h % len(_GENRES)],
        mood_descriptors=["nostalgic", "driving"] if h % 2 else ["warm", "hazy"],
        tempo_min=tempo,
        tempo_max=tempo + 10,
        structure_preferences=["strong hook", "short intro"],
        vocal_style="breathy lead vocal" if has_lyrics else None,
        instrumentation=["analog synth bass", "drum machine", "pads"],
        production_notes="[mock] wide stereo pads, tight low end",
    )


def blueprint(prompt: str) -> Blueprint:
    h = _h(prompt)
    bigger_chorus = "chorus" in _user_section(prompt, "Revision requested by the user").lower()
    chorus_s = 30.0 if bigger_chorus else 20.0
    lyrics = _user_section(prompt, "Lyrics") or None
    tempo = re.search(r'"tempo_min": (\d+)', prompt)
    return Blueprint(
        bpm=int(tempo.group(1)) + 4 if tempo else 100,
        key=["A minor", "C major", "F# minor", "E♭ major"][h % 4],
        sections=[
            Section(name="Intro", kind="intro", duration_s=10, energy=0.3),
            Section(name="Verse 1", kind="verse", duration_s=25, energy=0.5, lyrics=lyrics),
            Section(name="Chorus", kind="chorus", duration_s=chorus_s, energy=0.9),
            Section(name="Verse 2", kind="verse", duration_s=25, energy=0.55),
            Section(name="Chorus", kind="chorus", duration_s=chorus_s, energy=1.0),
            Section(name="Outro", kind="outro", duration_s=12, energy=0.3),
        ],
        style_tags=["mock", "synth", "drum machine", "warm"],
        arrangement_notes="[mock] build energy into each chorus",
    )


def critic(prompt: str) -> CriticOutput:
    indices = [int(i) for i in re.findall(r"### Candidate (\d+)", prompt)]
    h = _h(prompt)
    return CriticOutput(
        scores=[
            CandidateScore(
                index=i,
                mood_adherence=4 + (h >> i) % 6,
                genre_adherence=5 + (h >> (i + 3)) % 5,
                reference_adherence=6.0,
                structural_coherence=3 + (h >> (i + 7)) % 7,
                vocal_quality=6.5,
                critique=f"[mock] candidate {i} critique",
            )
            for i in indices
        ]
    )


def sample_placement(prompt: str) -> SamplePlacement:
    stems = re.findall(r"^Stem: (\w+)$", prompt, re.M)
    return SamplePlacement(
        usable_stems=[s for s in stems if s != "vocals"][:2],
        target_section="chorus",
        usage_notes="[mock] chop the melodic stem under the chorus",
    )


def mix_plan(prompt: str) -> MixPlan:
    return MixPlan(
        high_pass_hz=30,
        eq=[EqMove(kind="peak", freq_hz=300, gain_db=-1.5, q=1.0, why="[mock] less mud")],
        compression=BusCompression(threshold_db=-18, ratio=2),
        bus_notes="[mock] gentle glue compression",
    )


def master_plan(prompt: str) -> MasterPlan:
    return MasterPlan(target_lufs=-11.0, true_peak_db=-1.0, notes="[mock]")


def regeneration_plan(prompt: str) -> RegenerationPlan:
    """Keyword routing — also a sanity baseline for the real router's behavior."""
    text = _user_section(prompt, "Revision requested by the user").lower()
    rules = [
        (("take", "another version", "other version"), Stage.SELECTION),
        (("reverb", "vocals louder", "punchier", "mix", "balance"), Stage.MIXING),
        (("louder overall", "master", "brighter"), Stage.MASTERING),
        (
            ("chorus", "bridge", "structure", "longer", "shorter", "tempo", "faster", "slower"),
            Stage.BLUEPRINT,
        ),
        (("genre", "mood", "darker", "happier", "vibe", "instrument"), Stage.DIRECTION),
    ]
    for words, stage in rules:
        if any(w in text for w in words):
            return RegenerationPlan(entry_stage=stage, rationale=f"[mock] matched {stage.value}")
    return RegenerationPlan(entry_stage=Stage.GENERATION, rationale="[mock] default: new takes")


from omu.edits.mock import edit_routing  # noqa: E402 (the edit router imports the pipeline)
from omu.edits.router import EditRouting  # noqa: E402

MOCK_RESPONDERS: dict[type[BaseModel], MockResponder] = {
    CreativeBrief: brief,
    Blueprint: blueprint,
    CriticOutput: critic,
    SamplePlacement: sample_placement,
    MixPlan: mix_plan,
    MasterPlan: master_plan,
    RegenerationPlan: regeneration_plan,
    EditRouting: edit_routing,
}
