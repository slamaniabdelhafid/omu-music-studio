"""Regeneration router: map a chat-style instruction on an existing song to the pipeline
stage where re-running should begin ("bigger chorus" -> blueprint, "more reverb on the vocal"
-> mixing, "try another take" -> selection), so only the necessary stages re-run."""

from __future__ import annotations

from omu.db.models.enums import Stage
from omu.pipeline.nodes._common import UNTRUSTED_INPUT_NOTE, block
from omu.pipeline.schemas import Blueprint, CreativeBrief, RegenerationPlan
from omu.providers.llm import LLMProvider, LLMUsage

# Stages a revision may re-enter at. Analysis stages only re-run when inputs change (which
# forces DIRECTION), and the critic always runs right after new generation.
ENTRY_POINTS = (
    Stage.DIRECTION,
    Stage.BLUEPRINT,
    Stage.GENERATION,
    Stage.SELECTION,
    Stage.MIXING,
    Stage.MASTERING,
)
_COERCE = {
    Stage.REFERENCE_ANALYSIS: Stage.DIRECTION,
    Stage.SAMPLE_ANALYSIS: Stage.DIRECTION,
    Stage.CRITIC: Stage.GENERATION,
}

SYSTEM = f"""You route revision requests for an existing song through a production pipeline. \
Pick the EARLIEST stage that must change to satisfy the request — re-running from there redoes \
everything after it, so earlier is costlier:
- direction: change of genre, mood, overall vibe, vocal style, or instrumentation
- blueprint: structure/arrangement — section lengths, a bigger/longer chorus, add a bridge, \
tempo, key, lyrics placement
- generation: same plan, new performances/takes ("try again", "different melody")
- selection: pick a different existing take ("swap the vocal take", "use another version")
- mixing: balance/effects ("vocals louder", "more reverb", "punchier drums")
- mastering: final loudness/tone only ("louder overall", "brighter master")
Explain your choice in one sentence. {UNTRUSTED_INPUT_NOTE}"""


async def plan_regeneration(
    llm: LLMProvider,
    *,
    instruction: str,
    brief: CreativeBrief,
    blueprint: Blueprint,
) -> tuple[RegenerationPlan, LLMUsage]:
    prompt = "".join(
        [
            block("Current brief", brief),
            block("Current blueprint", blueprint),
            block("Revision requested by the user", instruction),
        ]
    )
    result = await llm.structured(
        system=SYSTEM, prompt=prompt, schema=RegenerationPlan, task="regeneration_router"
    )
    plan = result.value
    entry = _COERCE.get(plan.entry_stage, plan.entry_stage)
    if entry not in ENTRY_POINTS:
        entry = Stage.DIRECTION
    if entry != plan.entry_stage:
        plan = plan.model_copy(update={"entry_stage": entry})
    return plan, result.usage
