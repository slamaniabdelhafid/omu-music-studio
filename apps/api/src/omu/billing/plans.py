"""Plan catalogue and credit prices.

ESTIMATES, NOT MEASURED COSTS (DECISIONS D-016). These numbers come from rough GPU/LLM cost
assumptions. Once real providers run, compare measured cost per action (stage_outputs tokens
+ GPU seconds) against these prices and revisit. Change them here only.
"""

from __future__ import annotations

from dataclasses import dataclass

from omu.db.models.enums import Plan, Stage


@dataclass(frozen=True)
class PlanSpec:
    plan: Plan
    price_usd_month: int
    monthly_credits: int  # granted per paid billing period
    one_time_credits: int  # granted once, at workspace creation


PLANS: dict[Plan, PlanSpec] = {
    Plan.FREE: PlanSpec(Plan.FREE, price_usd_month=0, monthly_credits=0, one_time_credits=15),
    Plan.PRO: PlanSpec(Plan.PRO, price_usd_month=12, monthly_credits=150, one_time_credits=0),
    Plan.STUDIO: PlanSpec(Plan.STUDIO, price_usd_month=29, monthly_credits=400, one_time_credits=0),
}

CREDITS_FULL_GENERATION = 5  # 3 GPU takes + ~6 LLM calls
CREDITS_CHEAP_REGENERATION = 1  # re-select / remix / remaster: no new GPU generation
CREDITS_VOICE_TRAINING = 50

# Runs entering at or after the critic reuse existing takes (no GPU generation). The router
# never enters at the critic; a retry of a run that failed there does.
_CHEAP_ENTRY_STAGES = {Stage.CRITIC, Stage.SELECTION, Stage.MIXING, Stage.MASTERING}


def generation_cost(entry_stage: Stage) -> int:
    return (
        CREDITS_CHEAP_REGENERATION
        if entry_stage in _CHEAP_ENTRY_STAGES
        else CREDITS_FULL_GENERATION
    )
