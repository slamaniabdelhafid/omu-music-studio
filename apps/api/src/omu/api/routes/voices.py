"""The owner's voice profiles for the Create screen's "Sing it in my voice" switch (D-162).

Read-only: profiles are made on the server (scripts/voice.py). `conversion` says whether this
server can convert at all (VOICE_PROVIDER is not off); the switch is enabled only when it can
and a profile is ready.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter
from pydantic import BaseModel

from omu.api.deps import PrincipalDep, ProvidersDep, SessionDep
from omu.pipeline.schemas import VOICE_DISCLOSURE
from omu.services import voices

router = APIRouter(prefix="/v1", tags=["voices"])


class VoiceProfileOut(BaseModel):
    id: uuid.UUID
    name: str
    status: str
    converter: str


class VoicesOut(BaseModel):
    conversion: bool
    disclosure: str
    profiles: list[VoiceProfileOut]


@router.get("/voices")
async def list_voices(p: PrincipalDep, s: SessionDep, providers: ProvidersDep) -> VoicesOut:
    rows = await voices.conversion_profiles(s, p.workspace_id)
    return VoicesOut(
        conversion=providers.voice is not None,
        disclosure=VOICE_DISCLOSURE,
        profiles=[
            VoiceProfileOut(
                id=r.id, name=r.name, status=r.status.value, converter=r.converter or ""
            )
            for r in rows
        ],
    )
