"""`gpu.py bench PLAN.json` (D-146): fixed-seed A/B takes, straight through omu-gpu.

The pipeline derives every take's seed from its run's id, so it can't repeat a take with one setting
changed. The bench can: a plan names briefs, seeds and arms (the settings to compare), and each
job goes to the GPU service with exactly those parameters. Per take it records:
- the GPU seconds;
- what ACE-Step says it used (`acestep.json`: model, caption after its CoT step, metas);
- a Whisper transcript's lyric error rate against the brief's lyrics (D-143);
- the file.

Results go to `results.csv`, with blind copies for listening (`listen/` and `listen/key.csv`).

It contacts the GPU service only, never RunPod. It creates no songs, so the guard sees its work
through the pod's own activity report (D-146). It refuses a plan that still has "FILL ME" in it,
and stops at the first failed job.
"""

from __future__ import annotations

import asyncio
import csv
import functools
import hashlib
import json
import re
import secrets
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from omu.db.models import Asset
from omu.db.models.enums import AssetKind, AssetStatus
from omu.lyrics_metric import lyric_error
from omu.pipeline.captions import traits_from
from omu.providers.acestep_prompt import strip_arabic_diacritics
from omu.providers.gpu import REPORT, GpuClient
from omu.providers.reference_excerpt import reference_excerpt
from omu.providers.storage import validate_key

PLACEHOLDER = "FILL ME"
# What an arm may change. Anything else stays as the bench sends it for every arm.
ARM_PARAMS = frozenset(
    {"use_cot_caption", "use_cot_language", "time_signature", "dit_model", "use_lm"}
)
# D-110: three 100 s takes in about 61 GPU seconds on the RTX 4090 -> about 0.2 s per audio second.
GPU_S_PER_AUDIO_S = 0.21
GPU_S_PER_TRANSCRIPT = 3.0  # an estimate: not measured separately
# ACE-Step's keys at ca1e85f (acestep/constants.py VALID_KEYSCALES): a note, an optional sharp or
# flat, and the mode. A bare "D" isn't one of them.
_KEY_RE = re.compile(r"^[A-G](#|b|\u266f|\u266d)? (major|minor)$")
# What a bench arm may use as its reference (D-156): an upload from the reference box, or one of
# the owner's own masters.
REFERENCE_KINDS = frozenset({AssetKind.REFERENCE_UPLOAD, AssetKind.MASTER})


class BenchError(RuntimeError):
    pass


class Brief(BaseModel):
    caption: str
    lyrics: str | None = None
    bpm: int = Field(ge=40, le=220)
    key: str
    language: str | None = None  # ACE-Step's vocal_language code
    free_caption: str | None = None  # the short caption an Auto-mood arm sends (D-148)
    lyrics_original: str | None = None  # the unvocalised text, for the owner; never sent (D-157)
    lyrics_notes: str | None = None  # Latin and meanings, for the owner; never sent (D-158)
    draft: str | None = None  # set while a draft is unchecked: the bench refuses to run (D-157)

    @field_validator("key")
    @classmethod
    def _ace_step_key(cls, v: str) -> str:
        if PLACEHOLDER in v or _KEY_RE.match(v):
            return v
        raise ValueError(f"key {v!r}: ACE-Step needs a note and major or minor, e.g. 'D minor'")


class Arm(BaseModel):
    name: str
    params: dict[str, Any] = Field(default_factory=dict)
    strip_arabic_diacritics: bool = False
    reference_file: str | None = None  # a file on the server; cut to 30 s like the app does
    # Or a reference uploaded in the app (D-156): resolved to its stored file before the run.
    reference_asset_id: uuid.UUID | None = None
    # The caption (D-151): the brief's (A), the brief's short free one (B, Auto mood) or one made
    # from the reference file's measurements, with its tempo and key (C, Inspire).
    caption_mode: Literal["brief", "free", "reference"] = "brief"
    free_length: bool = False  # no duration: ACE-Step's own auto length (D-149)
    free_tempo: bool = False  # no bpm: the model chooses the tempo (D-153)

    @field_validator("params")
    @classmethod
    def _known(cls, v: dict[str, Any]) -> dict[str, Any]:
        unknown = set(v) - ARM_PARAMS
        if unknown:
            raise ValueError(f"an arm may set only {sorted(ARM_PARAMS)}, not {sorted(unknown)}")
        return v

    @model_validator(mode="after")
    def _one_reference(self) -> Arm:
        if self.reference_file and self.reference_asset_id:
            raise ValueError(f"arm {self.name}: a reference_file or a reference_asset_id, not both")
        return self


class Test(BaseModel):
    id: str
    briefs: list[str]
    arms: list[Arm]
    seeds: list[int] | None = None  # default: the plan's seeds
    batch: bool = False  # one call with batch_size = the number of seeds
    note: str = ""


class Plan(BaseModel):
    name: str
    duration_s: int = Field(ge=10, le=240)
    seeds: list[int] = Field(min_length=1, max_length=8)
    briefs: dict[str, Brief]
    tests: list[Test]
    transcribe: bool = True
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Plan:
        for t in self.tests:
            if missing := [b for b in t.briefs if b not in self.briefs]:
                raise ValueError(f"test {t.id} names unknown briefs {missing}")
            names = [a.name for a in t.arms]
            if len(set(names)) != len(names):
                raise ValueError(f"test {t.id} has two arms with the same name")
            for a in t.arms:
                if a.caption_mode == "free":
                    if missing := [b for b in t.briefs if not self.briefs[b].free_caption]:
                        raise ValueError(f"arm {a.name} needs a free_caption in briefs {missing}")
                if a.caption_mode == "reference" and not (a.reference_file or a.reference_asset_id):
                    raise ValueError(f"arm {a.name} needs a reference_file or a reference_asset_id")
        return self


async def resolve_reference_assets(
    plan: Plan, lookup: Callable[[uuid.UUID], Awaitable[Path]]
) -> Plan:
    """A copy of the plan where each arm's reference_asset_id has its stored file (D-156)."""
    out = plan.model_copy(deep=True)
    for t in out.tests:
        for a in t.arms:
            if a.reference_asset_id is not None:
                a.reference_file = str(await lookup(a.reference_asset_id))
    return out


async def reference_asset_path(s: AsyncSession, root: Path, asset_id: uuid.UUID) -> Path:
    """Where a reference asset's file is in local storage. Reads the database, never writes."""
    a = await s.get(Asset, asset_id)
    if a is None:
        raise BenchError(f"no asset {asset_id}")
    if a.kind not in REFERENCE_KINDS:
        raise BenchError(
            f"asset {asset_id} is a {a.kind.value}, not a reference upload or a master"
        )
    if a.status != AssetStatus.READY:
        raise BenchError(f"asset {asset_id} is not ready ({a.status.value})")
    return root / validate_key(a.storage_key)


@dataclass(frozen=True)
class Job:
    test: str
    arm: Arm
    brief: str
    seeds: tuple[int, ...]


@dataclass
class Row:
    test: str
    arm: str
    brief: str
    seed: int | None
    job_id: str = ""
    gpu_seconds: float | None = None
    takes_in_job: int = 0
    dit_model_requested: str = ""
    dit_model_used: str = ""
    lm_model: str = ""
    caption_used: str = ""
    language_used: str = ""
    wer: float | None = None
    wer_unit: str = ""
    file: str = ""
    error: str = ""


def placeholders(plan: Plan) -> list[str]:
    """Every field still holding the FILL ME marker, as a dotted path."""
    found = []
    for key, b in plan.briefs.items():
        for name in ("caption", "lyrics", "key", "language"):
            if PLACEHOLDER in str(getattr(b, name) or ""):
                found.append(f"briefs.{key}.{name}")
        if b.draft:
            found.append(f"briefs.{key}.draft")
    for t in plan.tests:
        for a in t.arms:
            if PLACEHOLDER in str(a.reference_file or ""):
                found.append(f"tests.{t.id}.arms.{a.name}.reference_file")
    return found


def jobs(plan: Plan) -> list[Job]:
    out = []
    for t in plan.tests:
        seeds = tuple(t.seeds or plan.seeds)
        for arm in t.arms:
            for brief in t.briefs:
                if t.batch:
                    out.append(Job(t.id, arm, brief, seeds))
                else:
                    out += [Job(t.id, arm, brief, (s,)) for s in seeds]
    return out


def job_params(plan: Plan, job: Job) -> dict[str, Any]:
    b = plan.briefs[job.brief]
    lyrics = b.lyrics or "[Instrumental]"
    if job.arm.strip_arabic_diacritics:
        lyrics = strip_arabic_diacritics(lyrics)
    caption, bpm, key = b.caption, b.bpm, b.key
    if job.arm.caption_mode == "free" and b.free_caption:
        caption = b.free_caption
    elif job.arm.caption_mode == "reference" and job.arm.reference_file:
        traits, measured_bpm, measured_key = _reference_traits(job.arm.reference_file)
        caption = ", ".join(traits) or b.caption
        bpm = round(measured_bpm) if measured_bpm else bpm
        key = measured_key or key
    params: dict[str, Any] = {
        "caption": caption,
        "lyrics": lyrics,
        "duration_s": plan.duration_s,
        "bpm": bpm,
        "key": key,
        "use_lm": True,
        "seed": job.seeds[0],
    }
    if len(job.seeds) > 1:  # one batched call (D-146)
        params |= {"batch_size": len(job.seeds), "seeds": list(job.seeds)}
    if b.language:
        params["vocal_language"] = b.language
    if job.arm.free_length:
        del params["duration_s"]
    if job.arm.free_tempo:
        del params["bpm"]
    return params | job.arm.params


@functools.lru_cache(maxsize=8)
def _reference_traits(path: str) -> tuple[list[str], float | None, str | None]:
    """Measured on the server's CPU, like the app's reference analysis, but without stems (they
    would need the GPU): the traits that need stems (vocals, drums) are left out here."""
    from omu.providers.dsp import analyze_sync

    f = analyze_sync(Path(path).read_bytes())
    return traits_from(f, {}), f.bpm, f.key


def job_inputs(job: Job) -> dict[str, bytes]:
    if not job.arm.reference_file:
        return {}
    data = Path(job.arm.reference_file).read_bytes()
    return {"reference": reference_excerpt(data, [])}  # no analysis here: the middle 30 s


def estimate(plan: Plan, *, usd_per_hour: float) -> list[str]:
    js = jobs(plan)
    takes = sum(len(j.seeds) for j in js)
    gpu_s = takes * plan.duration_s * GPU_S_PER_AUDIO_S
    if plan.transcribe:
        gpu_s += takes * GPU_S_PER_TRANSCRIPT
    return [
        f"{len(js)} GPU jobs, {takes} takes of {plan.duration_s} s.",
        f"GPU work: about {gpu_s / 60:.0f} min, about ${gpu_s / 3600 * usd_per_hour:.2f} at "
        f"${usd_per_hour:.2f}/h (an estimate from D-110's 0.2 GPU s per second of audio).",
        "The session's wall time (setup, waiting, listening) costs more than the GPU work.",
    ]


def _key(plan: Plan, params: dict[str, Any], inputs: dict[str, bytes]) -> str:
    fingerprint = {"plan": plan.name, "params": params}
    if "reference" in inputs:
        fingerprint["reference"] = hashlib.sha256(inputs["reference"]).hexdigest()
    return (
        "bench-" + hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:32]
    )


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _write_csv(path: Path, rows: list[Row]) -> None:
    names = [f.name for f in fields(Row)]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=names)
        writer.writeheader()
        writer.writerows(asdict(r) for r in rows)


def _blind_copies(out_dir: Path, rows: list[Row]) -> None:
    listen = out_dir / "listen"
    listen.mkdir(exist_ok=True)
    pairs = []
    for r in rows:
        if r.file and not r.error:
            name = f"{secrets.token_hex(3)}.flac"
            shutil.copyfile(r.file, listen / name)
            pairs.append(
                {
                    "listen_file": name,
                    "test": r.test,
                    "arm": r.arm,
                    "brief": r.brief,
                    "seed": r.seed,
                }
            )
    secrets.SystemRandom().shuffle(pairs)
    with (listen / "key.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["listen_file", "test", "arm", "brief", "seed"])
        writer.writeheader()
        writer.writerows(pairs)


def missing_files(plan: Plan) -> list[str]:
    """The plan's reference files that aren't on this machine (checked by the dry run too, so a
    missing file is found before a paid session, not in it)."""
    files = {a.reference_file for t in plan.tests for a in t.arms if a.reference_file}
    return [f for f in sorted(files) if not Path(f).is_file()]


async def run(
    plan: Plan,
    gpu: GpuClient,
    out_dir: Path,
    *,
    stop_on_error: bool = True,
    max_minutes: float | None = None,
    say: Callable[[str], None] = lambda _line: None,
    clock: Callable[[], float] = time.monotonic,
) -> list[Row]:
    if missing := placeholders(plan):
        raise BenchError(f"the plan still says {PLACEHOLDER} in: {', '.join(missing)}")
    if unresolved := [
        a.name for t in plan.tests for a in t.arms if a.reference_asset_id and not a.reference_file
    ]:
        raise BenchError(f"reference_asset_id not resolved to a file in arms {unresolved}")
    if absent := await asyncio.to_thread(missing_files, plan):
        raise BenchError(f"reference file not found: {', '.join(absent)}")
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    started = clock()
    rows: list[Row] = []
    all_jobs = jobs(plan)
    for n, job in enumerate(all_jobs, 1):
        if max_minutes is not None and clock() - started > max_minutes * 60:
            say(f"Time box of {max_minutes:g} min reached: stopping before job {n}.")
            break
        brief = plan.briefs[job.brief]
        requested = str(job.arm.params.get("dit_model") or "(the pod's default)")
        say(f"[{n}/{len(all_jobs)}] test {job.test}, arm {job.arm.name}, {job.brief}, {job.seeds}")
        try:
            params = job_params(plan, job)
            inputs = await asyncio.to_thread(job_inputs, job)
            result = await gpu.run("generate", params, inputs, _key(plan, params, inputs))
            report = json.loads(result.outputs[REPORT]) if REPORT in result.outputs else {}
            metas = report.get("metas") or {}
            takes = sorted(name for name in result.outputs if name.endswith(".flac"))
            for i, name in enumerate(takes):
                seed = job.seeds[i] if i < len(job.seeds) else None
                path = out_dir / job.test / job.arm.name / f"{job.brief}-{seed}.flac"
                data = result.outputs[name]
                await asyncio.to_thread(_save, path, data)
                row = Row(
                    job.test,
                    job.arm.name,
                    job.brief,
                    seed,
                    job_id=result.job_id,
                    gpu_seconds=result.gpu_seconds,
                    takes_in_job=len(takes),
                    dit_model_requested=requested,
                    dit_model_used=str(report.get("dit_model") or "(not reported: an older pod)"),
                    lm_model=str(report.get("lm_model") or ""),
                    caption_used=str(report.get("prompt") or ""),
                    language_used=str(metas.get("vocal_language") or metas.get("language") or ""),
                    file=str(path),
                )
                if plan.transcribe and brief.lyrics:
                    stt = await gpu.run(
                        "transcribe",
                        {},
                        {"audio": data},
                        "bench-stt-" + hashlib.sha256(data).hexdigest()[:32],
                    )
                    text = json.loads(stt.outputs["transcript.json"]).get("text", "")
                    if err := lyric_error(brief.lyrics, str(text)):
                        row.wer, row.wer_unit = err.rate, err.unit
                rows.append(row)
        except Exception as exc:  # recorded, then the bench stops: a failing pod wastes money
            rows.append(
                Row(
                    job.test,
                    job.arm.name,
                    job.brief,
                    job.seeds[0],
                    error=f"{type(exc).__name__}: {exc}"[:300],
                )
            )
            await asyncio.to_thread(_write_csv, out_dir / "results.csv", rows)
            if stop_on_error:
                say(f"Stopped at the first failed job: {rows[-1].error}")
                break
            continue
        await asyncio.to_thread(_write_csv, out_dir / "results.csv", rows)
    await asyncio.to_thread(_write_csv, out_dir / "results.csv", rows)
    await asyncio.to_thread(_blind_copies, out_dir, rows)
    return rows


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_run(plan: Plan, out_dir: Path) -> tuple[list[str], list[str]]:
    """Read-only (S2 2026-12-17, D-169): is a finished run complete, with nothing doubled or lost,
    and is each blind copy the same audio as its take? Returns (problems, summary). Never names
    which blind file is which take: the listening stays blind."""
    problems: list[str] = []
    with (out_dir / "results.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    def take(r: dict[str, str]) -> tuple[str, str, str, str]:
        return (r["test"], r["arm"], r["brief"], r["seed"])

    def name(t: tuple[str, str, str, str]) -> str:
        return f"test {t[0]}, arm {t[1]}, {t[2]}, seed {t[3]}"

    planned = [(j.test, j.arm.name, j.brief, str(s)) for j in jobs(plan) for s in j.seeds]
    # Some tests repeat another's request on purpose (test 0 is test a's default; d's "none" and
    # f's "A-controlled" are a's default too): the same settings and seed may give the same audio.
    request = {
        (j.test, j.arm.name, j.brief, str(s)): json.dumps(
            [
                j.brief,
                s,
                len(j.seeds),
                j.arm.params,
                j.arm.caption_mode,
                j.arm.free_length,
                j.arm.free_tempo,
                j.arm.strip_arabic_diacritics,
                j.arm.reference_file,
            ],
            sort_keys=True,
            default=str,
        )
        for j in jobs(plan)
        for s in j.seeds
    }
    good = [r for r in rows if not r["error"]]
    errors = len(rows) - len(good)
    counts: dict[tuple[str, str, str, str], int] = {}
    for r in good:
        counts[take(r)] = counts.get(take(r), 0) + 1
    problems += [f"doubled: {name(t)} ({n} rows)" for t, n in counts.items() if n > 1]
    problems += [f"missing: {name(t)}" for t in planned if t not in counts]
    problems += [f"not in the plan: {name(t)}" for t in counts if t not in planned]
    if errors:
        problems.append(f"{errors} row(s) with an error")
    by_job: dict[str, list[dict[str, str]]] = {}
    for r in good:
        by_job.setdefault(r["job_id"], []).append(r)
    for job_id, rs in by_job.items():
        if len(rs) != int(rs[0]["takes_in_job"] or 0):
            problems.append(f"job {job_id}: {len(rs)} rows for {rs[0]['takes_in_job']} takes")
    sha_of_take: dict[tuple[str, str, str, str], str] = {}
    for r in good:
        path = Path(r["file"])
        if not path.is_file():
            problems.append(f"file missing: {name(take(r))}")
        else:
            sha_of_take[take(r)] = _sha(path)
    requests_of_sha: dict[str, set[str]] = {}
    for t, sha in sha_of_take.items():
        requests_of_sha.setdefault(sha, set()).add(request.get(t, repr(t)))
    for sha, reqs in requests_of_sha.items():
        if len(reqs) > 1:
            same = sorted(name(t) for t, x in sha_of_take.items() if x == sha)
            problems.append(f"different settings, the same audio: {'; '.join(same)}")
    distinct = len(set(request.values()))
    by_request: dict[str, set[str]] = {}
    for t, sha in sha_of_take.items():
        by_request.setdefault(request.get(t, repr(t)), set()).add(sha)
    repeated = {r: shas for r, shas in by_request.items() if list(request.values()).count(r) > 1}
    identical = sum(1 for shas in repeated.values() if len(shas) == 1)
    models: dict[str, int] = {}
    for r in good:
        models[r["dit_model_used"]] = models.get(r["dit_model_used"], 0) + 1
    if set(models) != {"acestep-v15-turbo"}:
        problems.append("a take was made by a model that is not the 2B turbo acestep-v15-turbo")
    listen = out_dir / "listen"
    with (listen / "key.csv").open(encoding="utf-8", newline="") as kf:
        key = list(csv.DictReader(kf))
    blind = sorted(p.name for p in listen.glob("*.flac"))
    in_key = [k["listen_file"] for k in key]
    if sorted(in_key) != blind or len(set(in_key)) != len(in_key):
        problems.append(f"listen/ has {len(blind)} files but key.csv names {len(in_key)}")
    mismatched = 0
    for k in key:
        copy = listen / k["listen_file"]
        if copy.is_file() and _sha(copy) != sha_of_take.get(take(k)):
            problems.append(f"{k['listen_file']} is not the same audio as its take")
            mismatched += 1
    summary = [
        f"{len(good)} takes of {len(planned)} planned, {len(by_job)} GPU jobs, {errors} errors",
        f"{len(blind)} blind files, each the same audio as its take; key.csv has {len(key)} rows"
        if not mismatched and len(blind) == len(key)
        else f"{len(blind)} blind files, {mismatched} not matching; key.csv has {len(key)} rows",
        f"{distinct} different requests; {len(planned) - distinct} takes repeat one of them "
        f"by design; {identical} of {len(repeated)} repeated requests gave identical audio",
        "model used: " + ", ".join(f"{m} ({n})" for m, n in sorted(models.items())),
    ]
    others = sorted(
        p.name for p in out_dir.parent.glob(f"{plan.name}-*") if p.is_dir() and p != out_dir
    )
    if others:
        summary.append(f"other runs of this plan (not checked): {', '.join(others)}")
    return problems, summary
