"""The signed-in user's account summary."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from omu.api.deps import PrincipalDep, SessionDep, get_settings_dep
from omu.api.schemas import CostsOut, MeOut
from omu.billing import credits
from omu.billing.plans import (
    CREDITS_CHEAP_REGENERATION,
    CREDITS_FULL_GENERATION,
    CREDITS_VOICE_TRAINING,
)
from omu.config import Settings

router = APIRouter(prefix="/v1", tags=["account"])


@router.get("/me")
async def me(
    s: SessionDep, p: PrincipalDep, settings: Annotated[Settings, Depends(get_settings_dep)]
) -> MeOut:
    return MeOut(
        user_id=p.user_id,
        workspace_id=p.workspace_id,
        plan=p.plan,
        credits=await credits.balance(s, p.workspace_id),
        costs=CostsOut(
            full_generation=CREDITS_FULL_GENERATION,
            cheap_regeneration=CREDITS_CHEAP_REGENERATION,
            voice_training=CREDITS_VOICE_TRAINING,
        ),
        takes_per_song=settings.candidates_per_generation,
        personal_mode=settings.personal_mode,
        auth_mode=settings.auth_mode,
    )
