"""The Studio bench's data (D-127). Run with scripts/bench/env.sh sourced (never against the real
database: it refuses unless DATABASE_URL names omu_bench).

    seed.py owner                  # provision the built-in owner; prints its workspace id
    seed.py swap SONG_ID SONG.wav [--real]  # give a (mock-made) song a real-length song's audio

`swap` replaces the audio of the song's current version (its takes, mix, master) with SONG.wav,
and its stems with what the mock separator makes of it, exactly as a song made with real music
but the mock separator ends up. Asset rows get the new sizes, durations and hashes. With
--real, the stems are labelled as Demucs stems (quieter copies of the song, standing in for a
real separation), so the Studio shows five audio tracks, as for a song with real stems.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import sys
import uuid
from pathlib import Path

import soundfile as sf
from sqlalchemy import select

from omu.audio_codec import to_flac
from omu.auth.clerk import ClerkClaims
from omu.auth.principal import LOCAL_OWNER_ID, resolve_principal
from omu.config import get_settings
from omu.db.models import Asset, Song, SongVersion
from omu.db.models.enums import AssetKind
from omu.db.session import get_sessionmaker
from omu.providers.audio import MockStemSeparator
from omu.providers.audio_utils import scale_wav
from omu.providers.registry import build_providers


async def owner() -> None:
    async with get_sessionmaker()() as s:
        p = await resolve_principal(
            s, ClerkClaims(user_id=LOCAL_OWNER_ID, session_id=None), personal_mode=True
        )
        await s.commit()
        print(p.workspace_id)


async def swap(song_id: str, path: str, real: bool = False) -> None:
    data = Path(path).read_bytes()  # noqa: ASYNC240 (a one-off script)
    duration = sf.info(io.BytesIO(data)).duration
    stems = await MockStemSeparator().separate(data)
    if real:
        stems = {k: scale_wav(data, g) for k, g in zip(stems, (0.3, 0.35, 0.25, 0.3), strict=True)}
    storage = build_providers(get_settings()).storage
    async with get_sessionmaker()() as s:
        song = await s.get(Song, uuid.UUID(song_id))
        assert song is not None and song.current_version_id is not None
        version = await s.get(SongVersion, song.current_version_id)
        assert version is not None
        rows = (
            await s.scalars(select(Asset).where(Asset.generation_id == version.generation_id))
        ).all()
        for a in rows:
            if a.kind == AssetKind.STEM and a.stem_name in stems:
                body = stems[a.stem_name]
            elif a.kind in (AssetKind.MASTER, AssetKind.MIX, AssetKind.CANDIDATE_AUDIO):
                body = data
            else:
                continue
            if a.storage_key.endswith(".flac"):
                body = to_flac(body)  # stored as the pipeline stores it
            await storage.put(a.storage_key, body, a.content_type)
            if a.kind == AssetKind.STEM:
                a.meta = {**(a.meta or {}), "separator": "demucs" if real else "mock"}
            a.size_bytes, a.duration_s, a.sha256 = (
                len(body),
                duration,
                hashlib.sha256(body).hexdigest(),
            )
            print(f"{a.kind.value:16} {a.stem_name or '':7} {len(body) / 1e6:6.1f} MB")
        await s.commit()


if __name__ == "__main__":
    env = os.environ
    if not (
        "omu_bench" in env.get("DATABASE_URL", "")
        and env.get("OMU_NO_DOTENV") == "1"
        and env.get("APP_ENV") == "test"
        and env.get("LOCAL_STORAGE_DIR")
    ):
        sys.exit("Refused: source scripts/bench/env.sh first (it isolates the bench from .env).")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "owner":
        asyncio.run(owner())
    elif cmd == "swap" and len(sys.argv) in (4, 5):
        asyncio.run(swap(sys.argv[2], sys.argv[3], real=sys.argv[4:] == ["--real"]))
    else:
        sys.exit(__doc__)
