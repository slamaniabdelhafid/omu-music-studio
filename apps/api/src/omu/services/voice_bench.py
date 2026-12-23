"""The voice bake-off for GPU session S3 (D-163): which converter sings the owner's songs best.

No database: it talks to the GPU service and writes files only, so it runs from a checkout of
`work/voice` while the server's app stays on main. For each song (an AI master): the lead vocal
and instrumental are separated once; each training in the plan runs once on the owner's checked
recordings; then every arm converts every song's vocal, and the result is cleaned up and
remixed here on the CPU (vocal_fx). The listening copies get blind labels per song (A, B, C, D in
a random order); the key is a separate file, opened after listening.

Output (under data/voice-bench/, never in the app's library; it holds the owner's voice):
    listen/<song>/A.flac ...   listen/SHEET.md    (copy only this folder to listen)
    key/key.json  key/results.json                (which label is which tool, the numbers)
    key/models/<training>.zip                     (the trained voice models: private)
    key/work/<song>/...                           (stems and converted vocals, named by arm)

**Not verified on a GPU.** Conversion and training times are unknown until S3 measures them.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import secrets
import string
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import soundfile as sf
from pydantic import BaseModel, Field, model_validator

from omu import vocal_fx
from omu.providers.gpu import GpuClient
from omu.providers.voice import GpuVoiceConverter, short_reason
from omu.services import spool

CONVERTERS = ("applio", "seedvc", "yingmusic")
MAX_ARMS = 4  # blind labels A to D (owner's S3 plan)
# The pod's upload limits per file (apps/gpu config.py: max_blob_bytes, max_model_bytes). S3
# (D-203): a 24-bit FLAC of 67 MB was refused with a 413 after the GPU was already paid for.
MAX_AUDIO_BYTES = 60 * 1024 * 1024
MAX_ZIP_BYTES = 1536 * 1024 * 1024


def mb(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


def size_problems(plan: Plan, dataset_bytes: int | None = None) -> list[str]:
    """Every input the pod would refuse for its size, checked on the server with no GPU: each
    song and the voice clip against the 60 MiB audio limit, the training zip against 1.5 GiB."""
    files = [*(("song " + k, v) for k, v in plan.songs.items())]
    if plan.target:
        files.append(("target", plan.target))
    problems = []
    for what, path in files:
        size = Path(path).stat().st_size
        if size > MAX_AUDIO_BYTES:
            problems.append(
                f"{what} ({Path(path).name}) is {mb(size)}: over the pod's limit of "
                f"{mb(MAX_AUDIO_BYTES)} ({MAX_AUDIO_BYTES} bytes) per file. Make a smaller "
                "copy first, e.g. 16-bit FLAC: ffmpeg -i IN -c:a flac -sample_fmt s16 OUT.flac"
            )
    if dataset_bytes is not None and dataset_bytes > MAX_ZIP_BYTES:
        problems.append(
            f"the training zip is {mb(dataset_bytes)}: over the pod's limit of "
            f"{mb(MAX_ZIP_BYTES)}. Use fewer or shorter takes."
        )
    return problems


class Training(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,32}$")
    trainer: str = Field(pattern=r"^(applio|seedvc)$")
    settings: dict[str, Any] = Field(default_factory=dict)
    max_minutes: int = Field(90, ge=5, le=150)


class VoiceArm(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,32}$")
    converter: str
    model: str | None = None  # a training's name
    settings: dict[str, Any] = Field(default_factory=dict)


class Plan(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    songs: dict[str, str]  # name -> an AI song's audio file (a master)
    target: str | None = None  # a 3-30 s clip of the owner's voice (zero-shot converters)
    recordings: str | None = None  # the folder `voice_dataset.py check` passed
    train: list[Training] = Field(default_factory=list)
    arms: list[VoiceArm]

    @model_validator(mode="after")
    def _check(self) -> Plan:
        if not self.arms or len(self.arms) > MAX_ARMS:
            raise ValueError(f"1 to at most {MAX_ARMS} arms (blind labels A-D)")
        if len({a.name for a in self.arms}) != len(self.arms):
            raise ValueError("arm names must be different")
        trained = {t.name: t for t in self.train}
        for a in self.arms:
            if a.converter not in CONVERTERS:
                raise ValueError(f"arm {a.name}: converter must be one of {CONVERTERS}")
            if a.model is not None and a.model not in trained:
                raise ValueError(f"arm {a.name}: no training named {a.model!r}")
            if a.converter == "applio" and a.model is None:
                raise ValueError(f"arm {a.name}: applio needs a trained model")
            if a.model and trained[a.model].trainer != a.converter:
                raise ValueError(f"arm {a.name}: the {a.model} model is not for {a.converter}")
            if a.converter in ("seedvc", "yingmusic") and not self.target:
                raise ValueError(f"arm {a.name}: {a.converter} needs `target`, a clip of the owner")
        if self.train and not self.recordings:
            raise ValueError("training needs `recordings`")
        if not self.songs:
            raise ValueError("at least one song")
        return self


class BenchError(RuntimeError):
    pass


@dataclass
class Row:
    song: str
    arm: str
    label: str = ""
    file: str = ""
    gpu_seconds: float = 0.0
    converter_report: dict[str, Any] = field(default_factory=dict)
    cleanup: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    skipped: bool = False  # its tool or model is missing: the other arms go on


def describe(plan: Plan, *, usd_per_hour: float) -> list[str]:
    n_conv = len(plan.songs) * len(plan.arms)
    cap = sum(t.max_minutes for t in plan.train)
    lines = [
        f"Plan {plan.name}: {len(plan.songs)} separations, {len(plan.train)} training"
        f"{'s' if len(plan.train) != 1 else ''}, {n_conv} conversions.",
        f"  songs: {', '.join(plan.songs)}",
        *(f"  train {t.name}: {t.trainer}, at most {t.max_minutes} min" for t in plan.train),
        *(
            f"  arm {a.name}: {a.converter}"
            + (f" with the {a.model} model" if a.model else " zero-shot")
            for a in plan.arms
        ),
        f"GPU time, training: at most {cap} min (about ${cap / 60 * usd_per_hour:.2f} at "
        f"${usd_per_hour:.2f}/h). Separation and conversion times: not measured yet.",
    ]
    return lines


def _save(path: Path, data: bytes) -> None:
    """Write a GPU download as it came; its spool copy then goes (same exact-hash rule, D-060)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    spool.release_if_stored(path, hashlib.sha256(data).hexdigest())


def _to_flac(path: Path, wav: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    x, sr = sf.read(io.BytesIO(wav), always_2d=True)
    sf.write(str(path), x, sr, format="FLAC", subtype="PCM_24")


SHEET_HEAD = """# Voice bake-off: listening sheet

Listen to every label of one song before you score it. Don't open the key/ folder until the sheet
is full. Scores 1 (bad) to 5 (good).

- **Sounds like me:** is it your voice?
- **Natural:** does it sound sung by a person (no robotic or metallic sound)?
- **Artifacts:** what you hear that is wrong (clicks, buzzy breaths, lisp, wrong notes, echo).
- **Best:** mark the best one per song with an x.

| Song | Label | Sounds like me | Natural | Artifacts | Best |
|---|---|---|---|---|---|
"""


async def run(
    plan: Plan,
    gpu: GpuClient,
    out: Path,
    *,
    dataset: Callable[[Path], tuple[bytes, list[str]]] | None = None,
    max_minutes: float | None = None,
    say: Callable[[str], None] = lambda _line: None,
    clock: Callable[[], float] = time.monotonic,
) -> list[Row]:
    """Stops at the first error (GPU money) and at the time box, before a job that wouldn't fit.
    The listening copies, key and results are written whatever happens."""
    if dataset is None:
        from omu.voice_dataset import dataset_zip

        dataset = dataset_zip
    voice = GpuVoiceConverter(gpu)
    started = clock()

    def over(needs_minutes: float = 0.0) -> bool:
        """True when the time box is used up, or the next job (at most needs_minutes) would
        end after it: the GPU session's own cap would cut it and its result would be lost."""
        if max_minutes is None:
            return False
        if clock() - started + needs_minutes * 60 > max_minutes * 60:
            say(f"Time box of {max_minutes:g} min: not starting the next job.")
            return True
        return False

    rows: list[Row] = []

    async def stages() -> None:
        tools = [
            t
            for t in ("separator", "applio", "seedvc", "yingmusic")
            if t == "separator"
            or any(a.converter == t for a in plan.arms)
            or any(x.trainer == t for x in plan.train)
        ]
        say(f"Installing on the pod: {', '.join(tools)} (up to 45 min)...")
        setup = await voice.install(tools)
        installed = setup.status
        say(f"  {json.dumps(installed)}")
        for tool, why in setup.reasons.items():
            say(f"  {tool} failed: {why}")
        if setup.log:  # the install log, kept with the results (D-203)
            await asyncio.to_thread(_save, out / "key" / "setup.log", setup.log)
            say(f"  install log: {out / 'key' / 'setup.log'}")
        if installed.get("separator") != "ok":
            raise BenchError("the separator didn't install: nothing can run (see the pod's log)")
        target = await asyncio.to_thread(Path(plan.target).read_bytes) if plan.target else None
        separated: dict[str, tuple[bytes, bytes]] = {}
        models: dict[str, bytes] = {}
        for song, path in plan.songs.items():
            if over():
                return
            say(f"Separating {song}...")
            sep = await voice.separate_vocals(await asyncio.to_thread(Path(path).read_bytes))
            separated[song] = (sep.vocals, sep.instrumental)
            work = out / "key" / "work" / song
            await asyncio.to_thread(_save, work / "lead_vocal.flac", sep.vocals)
            await asyncio.to_thread(_save, work / "instrumental.flac", sep.instrumental)
            say(f"  separated with {sep.separator}")
        if plan.train:
            assert plan.recordings is not None
            data, used = await asyncio.to_thread(dataset, Path(plan.recordings))
            say(f"Training data: {len(used)} take(s), {len(data) / 1e6:.1f} MB")
            for t in plan.train:
                if over(t.max_minutes):
                    break  # the arms without this model are skipped; zero-shot ones still run
                if installed.get(t.trainer) != "ok":
                    say(f"Skipping training {t.name}: {t.trainer} is not installed.")
                    continue
                say(f"Training {t.name} ({t.trainer}, at most {t.max_minutes} min)...")
                settings = {**t.settings, "max_minutes": t.max_minutes}
                trained = await voice.train(data, trainer=t.trainer, settings=settings)
                models[t.name] = trained.model
                keep = out / "key" / "models" / f"{t.name}.zip"
                await asyncio.to_thread(_save, keep, trained.model)
                say(f"  trained: {json.dumps(trained.report)}")
        for song, (vocals, instrumental) in separated.items():
            for arm in plan.arms:
                if over():
                    return
                say(f"Converting {song} with {arm.name}...")
                row = Row(song, arm.name)
                rows.append(row)
                if installed.get(arm.converter) != "ok" or (arm.model and arm.model not in models):
                    row.error = (
                        f"{arm.converter} is not installed on the pod"
                        if installed.get(arm.converter) != "ok"
                        else f"the {arm.model} model wasn't trained"
                    )
                    row.skipped = True
                    say(f"  skipped: {row.error}")
                    continue
                try:
                    conv = await voice.convert(
                        vocals, converter=arm.converter, settings=arm.settings,
                        model=models.get(arm.model) if arm.model else None,
                        target=target if arm.converter != "applio" else None,
                    )  # fmt: skip
                    row.converter_report = conv.report
                    work = out / "key" / "work" / song
                    await asyncio.to_thread(_save, work / f"{arm.name}.converted.flac", conv.audio)
                    remix, row.cleanup = await asyncio.to_thread(
                        vocal_fx.finish_wav, conv.audio, vocals, instrumental
                    )
                    await asyncio.to_thread(_to_flac, work / f"{arm.name}.remix.flac", remix)
                    row.file = str(work / f"{arm.name}.remix.flac")
                except Exception as exc:
                    row.error = f"{type(exc).__name__}: {short_reason(exc)}"
                    say(f"  failed: {row.error}. Stopping (fix it, then run again).")
                    return

    try:
        await stages()
    finally:  # what finished is always labelled and listed, even after a stop or an error
        await asyncio.to_thread(_blind, plan, rows, out)
    return rows


def _blind(plan: Plan, rows: list[Row], out: Path) -> None:
    """listen/ holds only the labelled copies and the sheet. Everything that could tell a label's
    tool (the key, the numbers, the work files named after the arms, the models) is in key/."""
    rng = secrets.SystemRandom()
    key: dict[str, dict[str, str]] = {}
    sheet = [SHEET_HEAD]
    written: list[Path] = []
    for song in plan.songs:
        done = [r for r in rows if r.song == song and r.file and not r.error]
        rng.shuffle(done)
        key[song] = {}
        for label, r in zip(string.ascii_uppercase, done, strict=False):
            r.label = label
            key[song][label] = r.arm
            dest = out / "listen" / song / f"{label}.flac"
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Decoded and written again: no tag or encoder detail of the tool's file comes along.
            x, sr = sf.read(r.file, always_2d=True)
            sf.write(str(dest), x, sr, format="FLAC", subtype="PCM_24")
            written.append(dest)
            sheet.append(f"| {song} | {label} |  |  |  |  |" + chr(10))
    (out / "listen").mkdir(parents=True, exist_ok=True)
    (out / "listen" / "SHEET.md").write_text("".join(sheet), encoding="utf-8")
    now = time.time()
    for f in written:
        os.utime(f, (now, now))  # one time for all: the writing order says nothing
    (out / "key").mkdir(parents=True, exist_ok=True)
    (out / "key" / "key.json").write_text(json.dumps(key, indent=2), encoding="utf-8")
    (out / "key" / "results.json").write_text(
        json.dumps([asdict(r) for r in rows], indent=2, ensure_ascii=False), encoding="utf-8"
    )
