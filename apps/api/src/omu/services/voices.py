"""Voice profiles for conversion (D-162): the owner's own voice, nobody else's.

A profile is ready for conversion when it names a converter and has what that converter needs:
Applio a trained model (a zip with model.pth and model.index), Seed-VC and YingMusic a clip of
the owner's voice (Seed-VC may also have a fine-tuned model). Profiles are made on the server
with scripts/voice.py (after training in a GPU session), never from a file someone sends in.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from omu.audio_codec import probe
from omu.db.models import VoiceProfile
from omu.db.models.enums import AssetKind, VoiceProfileStatus
from omu.providers.registry import Providers

CONVERTERS = ("applio", "seedvc", "yingmusic")
SETTINGS = ("pitch", "index_rate", "protect", "volume_envelope", "steps", "cfg_rate")
CLIP_SECONDS = (3.0, 30.0)  # Seed-VC's reference clips: 1-30 s; a few seconds at least


class InvalidVoice(ValueError):
    pass


def _zip_names(data: bytes) -> list[str]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return z.namelist()
    except zipfile.BadZipFile as exc:
        raise InvalidVoice("the voice model must be a zip") from exc


def check_profile(
    converter: str, settings: dict[str, Any], model: bytes | None, target: bytes | None
) -> None:
    if converter not in CONVERTERS:
        raise InvalidVoice(f"converter must be one of {CONVERTERS}")
    for k, v in settings.items():
        if k not in SETTINGS:
            raise InvalidVoice(f"unknown setting {k!r}; known: {SETTINGS}")
        if isinstance(v, bool) or not isinstance(v, int | float):
            raise InvalidVoice(f"setting {k!r} must be a number")
    if model is not None:
        names = _zip_names(model)
        if not any(n.endswith(".pth") for n in names):
            raise InvalidVoice("the voice model zip has no .pth weights")
        if converter == "applio" and not any(n.endswith(".index") for n in names):
            raise InvalidVoice("an Applio voice model needs its .index file too")
    if converter == "applio" and model is None:
        raise InvalidVoice("Applio needs a trained voice model")
    if converter in ("seedvc", "yingmusic"):
        if target is None:
            raise InvalidVoice(f"{converter} needs a clip of the owner's voice")
        info = probe(target)
        if info is None:
            raise InvalidVoice("the clip of the owner's voice is not readable audio")
        lo, hi = CLIP_SECONDS
        if not lo <= info.duration_s <= hi:
            raise InvalidVoice(f"the clip must be {lo:g} to {hi:g} seconds long")


async def register(
    s: AsyncSession,
    providers: Providers,
    workspace_id: uuid.UUID,
    *,
    name: str,
    converter: str,
    model: bytes | None = None,
    target: bytes | None = None,
    settings: dict[str, Any] | None = None,
) -> VoiceProfile:
    """Store the model and clip as assets and add a ready profile (in the caller's transaction)."""
    from omu.studio.jobs import save_asset  # the same asset writer the Studio and stems use

    settings = dict(settings or {})
    check_profile(converter, settings, model, target)
    meta = {"origin": "scripts/voice.py", "converter": converter}
    model_id = target_id = None
    if model is not None:
        asset = await save_asset(
            s, providers, workspace_id=workspace_id, kind=AssetKind.VOICE_MODEL, data=model,
            content_type="application/zip", meta=meta,
        )  # fmt: skip
        model_id = asset.id
    if target is not None:
        asset = await save_asset(
            s, providers, workspace_id=workspace_id, kind=AssetKind.VOICE_CLIP, data=target,
            content_type="audio/wav", meta=meta,
        )  # fmt: skip
        target_id = asset.id
    profile = VoiceProfile(
        workspace_id=workspace_id,
        name=name[:200],
        status=VoiceProfileStatus.READY,
        converter=converter,
        settings=settings,
        model_asset_id=model_id,
        target_asset_id=target_id,
    )
    s.add(profile)
    await s.flush()
    return profile


async def conversion_profiles(s: AsyncSession, workspace_id: uuid.UUID) -> list[VoiceProfile]:
    """This workspace's profiles set up for conversion, newest first."""
    rows = await s.scalars(
        select(VoiceProfile)
        .where(VoiceProfile.workspace_id == workspace_id, VoiceProfile.converter.is_not(None))
        .order_by(VoiceProfile.created_at.desc())
    )
    return list(rows)
