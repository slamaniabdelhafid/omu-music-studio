"""`gpu.py bench` (D-146): fixed-seed A/B takes straight through omu-gpu, without songs, so two
settings can be compared fairly. Against the fake omu-gpu host of test_gpu_client."""

from __future__ import annotations

import csv
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from omu.providers.gpu import GpuClient
from omu.services import gpu_bench
from tests.unit.test_gpu_client import KEY, FakeHost

PLAN_FILE = Path(__file__).resolve().parents[2] / "scripts" / "bench_plans" / "ab-first-run.json"


def _plan_text() -> str:
    """The owner's first-run plan is private and not part of the public copy: skip without it."""
    if not PLAN_FILE.exists():
        pytest.skip("the private bench plan scripts/bench_plans/ab-first-run.json is absent")
    return PLAN_FILE.read_text(encoding="utf-8")


def plan(**over: Any) -> gpu_bench.Plan:
    raw: dict[str, Any] = {
        "name": "t",
        "duration_s": 60,
        "seeds": [1111, 2222],
        "briefs": {
            "en": {
                "caption": "alt-rock, female vocal",
                "lyrics": "[Verse]\nStreetlights flicker on the highway home",
                "bpm": 148,
                "key": "E minor",
            }
        },
        "tests": [
            {
                "id": "a",
                "briefs": ["en"],
                "arms": [
                    {"name": "default"},
                    {"name": "cot-off", "params": {"use_cot_caption": False}},
                ],
            }
        ],
    }
    raw.update(over)
    return gpu_bench.Plan.model_validate(raw)


def gpu(host: FakeHost, seen: list[dict[str, Any]]) -> GpuClient:
    original = host.handler

    def spy(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/v1/jobs" and r.method == "POST":
            seen.append(json.loads(r.content))
        return original(r)

    http = httpx.AsyncClient(base_url="https://gpu.test", transport=httpx.MockTransport(spy))
    return GpuClient(
        "https://gpu.test", KEY, http=http, poll_s=0, spool_dir=Path(tempfile.mkdtemp())
    )


def host_with_report() -> FakeHost:
    host = FakeHost()
    host.outputs = {
        "take.flac": host.outputs["take.flac"],
        "acestep.json": json.dumps(
            {"dit_model": "acestep-v15-turbo", "lm_model": "lm-1.7B", "prompt": "rewritten"}
        ).encode(),
        "transcript.json": json.dumps(
            {"text": "streetlights flicker on the highway home"}
        ).encode(),
    }
    return host


def test_jobs_expand_per_seed_or_as_one_batch() -> None:
    p = plan()
    assert len(gpu_bench.jobs(p)) == 4  # 1 brief x 2 arms x 2 seeds
    batched = plan(tests=[{"id": "c", "briefs": ["en"], "arms": [{"name": "b"}], "batch": True}])
    [job] = gpu_bench.jobs(batched)
    assert job.seeds == (1111, 2222)


def test_the_dry_run_estimate_names_its_assumption() -> None:
    lines = gpu_bench.estimate(plan(), usd_per_hour=0.90)
    assert any("4 takes" in ln for ln in lines)
    assert any("estimate" in ln for ln in lines)


async def test_a_run_writes_one_row_per_take_with_what_ace_step_used(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    rows = await gpu_bench.run(plan(), gpu(host_with_report(), seen), tmp_path)
    assert len(rows) == 4 and not any(r.error for r in rows)
    generate = [j for j in seen if j["kind"] == "generate"]
    assert [j["params"]["seed"] for j in generate] == [1111, 2222, 1111, 2222]
    assert "use_cot_caption" not in generate[0]["params"]
    assert generate[2]["params"]["use_cot_caption"] is False
    assert len({j["idempotency_key"] for j in generate}) == 4  # never a cached take
    first = rows[0]
    assert (first.dit_model_used, first.caption_used, first.wer) == (
        "acestep-v15-turbo",
        "rewritten",
        0.0,
    )
    assert os.path.exists(first.file)  # noqa: ASYNC240
    with (tmp_path / "results.csv").open(encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == 4
    key = list(csv.DictReader((tmp_path / "listen" / "key.csv").open(encoding="utf-8")))
    assert len(key) == 4 and all((tmp_path / "listen" / k["listen_file"]).exists() for k in key)


async def test_it_stops_at_the_first_failed_job(tmp_path: Path) -> None:
    host = host_with_report()
    host.job_status = "failed"
    rows = await gpu_bench.run(plan(), gpu(host, []), tmp_path)
    assert len(rows) == 1 and rows[0].error


async def test_placeholders_are_refused_before_any_job(tmp_path: Path) -> None:
    p = plan(
        briefs={"song2": {"caption": "FILL ME", "lyrics": "FILL ME", "bpm": 100, "key": "A minor"}},
        tests=[{"id": "e", "briefs": ["song2"], "arms": [{"name": "x"}]}],
    )
    assert gpu_bench.placeholders(p) == ["briefs.song2.caption", "briefs.song2.lyrics"]
    seen: list[dict[str, Any]] = []
    with pytest.raises(gpu_bench.BenchError, match="FILL ME"):
        await gpu_bench.run(p, gpu(host_with_report(), seen), tmp_path)
    assert seen == []


def test_the_arabic_normaliser_and_a_reference_are_per_arm(tmp_path: Path) -> None:
    ref = tmp_path / "ref.wav"
    import io

    import numpy as np
    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, np.zeros((44_100 * 40, 2), dtype="float32"), 44_100, format="WAV")
    ref.write_bytes(buf.getvalue())
    p = plan(
        briefs={"d": {"caption": "c", "lyrics": "كُنْتِي", "bpm": 106, "key": "C minor"}},
        tests=[
            {
                "id": "e",
                "briefs": ["d"],
                "arms": [
                    {"name": "stripped", "strip_arabic_diacritics": True},
                    {"name": "ref", "reference_file": str(ref)},
                ],
            }
        ],
    )
    jobs = gpu_bench.jobs(p)
    stripped = gpu_bench.job_params(p, jobs[0])
    assert stripped["lyrics"] == "كنتي"
    assert gpu_bench.job_inputs(jobs[0]) == {}
    assert set(gpu_bench.job_inputs(jobs[2])) == {"reference"}


def test_the_shipped_first_run_plan_is_valid_and_leaves_e0_and_xl_out() -> None:
    p = gpu_bench.Plan.model_validate_json(_plan_text())
    assert p.duration_s == 60 and p.seeds == [1111, 2222, 3333]
    ids = [t.id for t in p.tests]
    assert ids == ["0", "a", "c", "d", "e", "f"]  # no b (XL) and no E0 in the first run
    f = next(t for t in p.tests if t.id == "f")
    assert [a.name for a in f.arms] == ["A-controlled", "A-no-tempo", "B-auto", "C-reference"]
    assert [a.caption_mode for a in f.arms] == ["brief", "brief", "free", "reference"]  # D-151
    assert [a.free_tempo for a in f.arms] == [False, True, False, False]  # D-153
    arms = {a.name for t in p.tests for a in t.arms}
    assert not any("xl" in a for a in arms)
    assert all("dit_model" not in a.params for t in p.tests for a in t.arms)
    # The owner checked both drafts (2026-12-09): nothing is left to fill in or check.
    assert gpu_bench.placeholders(p) == []
    arabic, song2 = p.briefs["arabic_vocalised"], p.briefs["song2_vocalised"]
    assert arabic.lyrics_original == p.briefs["arabic"].lyrics  # the unvocalised text, kept
    assert arabic.draft is None  # approved by the owner, 2026-12-09
    assert (song2.bpm, song2.key) == (100, "D minor")  # the owner, 2026-12-06
    # D-158: the song2 draft mixes the owner's two blocks; both kept, labelled, never sent.
    assert song2.draft is None  # approved by the owner, 2026-12-09
    assert "BLOCK 1" in (song2.lyrics_original or "") and "BLOCK 2" in (song2.lyrics_original or "")
    assert song2.lyrics_notes and "Latin" in song2.lyrics_notes
    import re

    assert not re.search(r"[A-Za-z]", re.sub(r"\[[a-z]+\]", "", song2.lyrics or ""))  # Arabic only
    assert [ln for ln in (song2.lyrics or "").splitlines() if ln.startswith("[")] == [
        "[verse]",
        "[chorus]",
        "[verse]",
        "[chorus]",
        "[outro]",
    ]
    for word in ("bpm", "tempo", "hijaz", "nahawand", "minor", "major"):
        assert word not in song2.caption.lower()  # tempo and key have their own fields (D-142)
    refs = {a.reference_file for t in p.tests for a in t.arms if a.reference_file}
    assert refs == {"/srv/omu/data/bench/reference.wav"}


def test_arms_can_free_the_caption_and_the_length(tmp_path: Path) -> None:
    """D-151, the A/B arms: A controlled (the brief's caption and a length), B auto (a short free
    caption, no length), C reference-only (the caption from the reference, its excerpt sent)."""
    import io

    import numpy as np
    import soundfile as sf

    ref = tmp_path / "ref.wav"
    buf = io.BytesIO()
    t = np.arange(44_100 * 40) / 44_100
    x = (0.3 * np.sin(2 * np.pi * 110 * t)).astype("float32")
    sf.write(buf, np.stack([x, x], 1), 44_100, format="WAV")
    ref.write_bytes(buf.getvalue())
    p = plan(
        briefs={
            "en": {
                "caption": "alt-rock, anthemic, nostalgic",
                "free_caption": "alt-rock, guitars, female vocals",
                "lyrics": "[Verse]\nla",
                "bpm": 148,
                "key": "E minor",
            }
        },
        tests=[
            {
                "id": "f",
                "briefs": ["en"],
                "arms": [
                    {"name": "A-controlled"},
                    {"name": "B-auto", "caption_mode": "free", "free_length": True},
                    {
                        "name": "C-reference",
                        "caption_mode": "reference",
                        "reference_file": str(ref),
                    },
                ],
            }
        ],
    )
    a, b, c = (gpu_bench.job_params(p, j) for j in gpu_bench.jobs(p)[::2])
    assert a["caption"] == "alt-rock, anthemic, nostalgic" and a["duration_s"] == 60
    assert b["caption"] == "alt-rock, guitars, female vocals" and "duration_s" not in b
    assert c["caption"] != a["caption"] and "alt-rock" not in c["caption"]
    assert set(gpu_bench.job_inputs(gpu_bench.jobs(p)[4])) == {"reference"}


def test_a_free_arm_needs_a_free_caption_in_the_brief() -> None:
    with pytest.raises(ValueError, match="free_caption"):
        plan(tests=[{"id": "f", "briefs": ["en"], "arms": [{"name": "B", "caption_mode": "free"}]}])


def test_the_no_tempo_arm_sends_no_bpm() -> None:
    p = plan(
        tests=[{"id": "f", "briefs": ["en"], "arms": [{"name": "no-tempo", "free_tempo": True}]}]
    )
    params = gpu_bench.job_params(p, gpu_bench.jobs(p)[0])
    assert "bpm" not in params and params["key"] == "E minor"


async def test_a_missing_reference_file_is_refused_before_any_job(tmp_path: Path) -> None:
    p = plan(
        tests=[
            {
                "id": "d",
                "briefs": ["en"],
                "arms": [{"name": "ref", "reference_file": str(tmp_path / "missing.wav")}],
            }
        ]
    )
    seen: list[dict[str, Any]] = []
    with pytest.raises(gpu_bench.BenchError, match=r"missing\.wav"):
        await gpu_bench.run(p, gpu(host_with_report(), seen), tmp_path / "out")
    assert seen == []
    # The dry run names it too, before anyone pays for a session.
    assert gpu_bench.missing_files(p) == [str(tmp_path / "missing.wav")]


async def test_an_arm_can_name_a_reference_asset_instead_of_a_file(tmp_path: Path) -> None:
    """D-156: a reference uploaded in the app (its asset id) instead of a file copied by hand."""
    import io
    import uuid

    import numpy as np
    import soundfile as sf

    ref = tmp_path / "uploaded.wav"
    buf = io.BytesIO()
    sf.write(buf, np.zeros((44_100 * 40, 2), dtype="float32"), 44_100, format="WAV")
    ref.write_bytes(buf.getvalue())
    asset_id = uuid.uuid4()
    p = plan(
        tests=[
            {
                "id": "f",
                "briefs": ["en"],
                "arms": [
                    {"name": "C", "caption_mode": "reference", "reference_asset_id": str(asset_id)}
                ],
            }
        ]
    )
    asked: list[uuid.UUID] = []

    async def lookup(aid: uuid.UUID) -> Path:
        asked.append(aid)
        return ref

    resolved = await gpu_bench.resolve_reference_assets(p, lookup)
    arm = resolved.tests[0].arms[0]
    assert asked == [asset_id] and arm.reference_file == str(ref)
    assert arm.reference_asset_id == asset_id  # kept, for the record
    assert set(gpu_bench.job_inputs(gpu_bench.jobs(resolved)[0])) == {"reference"}
    assert p.tests[0].arms[0].reference_file is None  # the original plan is unchanged


async def test_an_unresolved_reference_asset_is_refused_before_any_job(tmp_path: Path) -> None:
    import uuid

    p = plan(
        tests=[
            {
                "id": "d",
                "briefs": ["en"],
                "arms": [{"name": "r", "reference_asset_id": str(uuid.uuid4())}],
            }
        ]
    )
    seen: list[dict[str, Any]] = []
    with pytest.raises(gpu_bench.BenchError, match="reference_asset_id"):
        await gpu_bench.run(p, gpu(host_with_report(), seen), tmp_path / "out")
    assert seen == []


def test_an_arm_names_a_file_or_an_asset_not_both() -> None:
    import uuid

    arm = {"name": "r", "reference_file": "/x.wav", "reference_asset_id": str(uuid.uuid4())}
    with pytest.raises(ValueError, match="not both"):
        plan(tests=[{"id": "d", "briefs": ["en"], "arms": [arm]}])


def test_a_key_needs_its_mode_as_ace_step_reads_it() -> None:
    """ACE-Step accepts only '<note>[#|b] major|minor' (acestep/constants.py at ca1e85f)."""
    brief = {"caption": "c", "lyrics": "l", "bpm": 100}
    for good in ("D minor", "F# major", "Bb minor", "FILL ME: D major or D minor"):
        plan(briefs={"en": {**brief, "key": good}})
    with pytest.raises(ValueError, match="major or minor"):
        plan(briefs={"en": {**brief, "key": "D"}})


def test_a_draft_brief_is_refused_and_its_original_lyrics_are_never_sent() -> None:
    """D-157: a vocalisation drafted by an AI tool stays blocked until the owner removes `draft`."""
    p = plan(
        briefs={
            "en": {
                "caption": "c",
                "lyrics": "vocalised",
                "lyrics_original": "plain",
                "lyrics_notes": "Latin: plain",
                "draft": "DRAFT: check every line",
                "bpm": 100,
                "key": "D minor",
            }
        },
        tests=[{"id": "e", "briefs": ["en"], "arms": [{"name": "x"}]}],
    )
    assert gpu_bench.placeholders(p) == ["briefs.en.draft"]
    params = gpu_bench.job_params(p, gpu_bench.jobs(p)[0])
    assert params["lyrics"] == "vocalised" and "plain" not in json.dumps(params)
    assert "Latin" not in json.dumps(params)  # lyrics_notes is never sent either


# --- the read-only check of a finished run (S2 2026-12-17, D-169) --------------------------------


def finished_run(tmp: Path, *, model: str = "acestep-v15-turbo") -> tuple[gpu_bench.Plan, Path]:
    """A run folder as `run` leaves it: results.csv, the takes, listen/ and listen/key.csv."""
    p = gpu_bench.Plan.model_validate_json(_plan_text())
    out = tmp / "run"
    rows = []
    for n, job in enumerate(gpu_bench.jobs(p)):
        for seed in job.seeds:
            path = out / job.test / job.arm.name / f"{job.brief}-{seed}.flac"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"audio {job.test} {job.arm.name} {job.brief} {seed}".encode())
            rows.append(
                gpu_bench.Row(
                    job.test,
                    job.arm.name,
                    job.brief,
                    seed,
                    job_id=f"j{n}",
                    takes_in_job=len(job.seeds),
                    dit_model_used=model,
                    file=str(path),
                )
            )
    gpu_bench._write_csv(out / "results.csv", rows)
    gpu_bench._blind_copies(out, rows)
    return p, out


def test_a_complete_run_passes_the_check(tmp_path: Path) -> None:
    p, out = finished_run(tmp_path)
    problems, summary = gpu_bench.check_run(p, out)
    assert problems == []
    assert "54 takes of 54 planned, 52 GPU jobs, 0 errors" in summary
    assert "54 blind files, each the same audio as its take; key.csv has 54 rows" in summary
    assert "model used: acestep-v15-turbo (54)" in summary


def test_the_check_finds_doubled_lost_and_mismatched_takes(tmp_path: Path) -> None:
    p, out = finished_run(tmp_path)
    with (out / "results.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rows.append(dict(rows[0]))  # doubled
    lost = rows.pop(5)  # lost
    with (out / "results.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    blind = sorted((out / "listen").glob("*.flac"))
    blind[0].write_bytes(b"something else")  # a blind copy that isn't its take
    problems, _ = gpu_bench.check_run(p, out)
    text = "\n".join(problems)
    first = rows[0]
    assert (
        f"doubled: test {first['test']}, arm {first['arm']}, {first['brief']}, seed {first['seed']}"
        in text
    )
    assert (
        f"missing: test {lost['test']}, arm {lost['arm']}, {lost['brief']}, seed {lost['seed']}"
        in text
    )
    assert f"{blind[0].name} is not the same audio as its take" in text


def test_the_check_names_another_model_and_never_prints_the_key(tmp_path: Path) -> None:
    p, out = finished_run(tmp_path, model="acestep-v15-xl-turbo")
    problems, summary = gpu_bench.check_run(p, out)
    assert any("model used: acestep-v15-xl-turbo (54)" in x for x in summary)
    assert any("not the 2B turbo" in x for x in problems)
    with (out / "listen" / "key.csv").open(encoding="utf-8") as f:
        names = [r["listen_file"] for r in csv.DictReader(f)]
    assert not any(n in line for n in names for line in problems + summary)  # stays blind


def test_repeated_requests_may_be_the_same_audio_but_other_takes_may_not(tmp_path: Path) -> None:
    """Tests 0, a-default and f-A-controlled (dialect) and a-default, d-none and f-A-controlled
    (English) send the same request with the same seed: identical audio there is by design."""
    p, out = finished_run(tmp_path)
    with (out / "results.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    same = [
        r
        for r in rows
        if r["brief"] == "english"
        and r["seed"] == "1111"
        and (r["test"], r["arm"]) in {("a", "default"), ("d", "none"), ("f", "A-controlled")}
    ]
    assert len(same) == 3
    for r in same:
        Path(r["file"]).write_bytes(b"one deterministic take")
    import shutil

    shutil.rmtree(out / "listen")
    gpu_bench._blind_copies(
        out,
        [
            gpu_bench.Row(
                **{
                    **r,
                    "seed": int(r["seed"]),
                    "takes_in_job": int(r["takes_in_job"]),
                    "gpu_seconds": None,
                    "wer": None,
                }
            )
            for r in rows
        ],
    )
    problems, summary = gpu_bench.check_run(p, out)
    assert problems == []
    assert (
        "44 different requests; 10 takes repeat one of them by design; "
        "1 of 6 repeated requests gave identical audio"
    ) in summary
    other = next(r for r in rows if r["test"] == "a" and r["arm"] == "cot-off")
    Path(other["file"]).write_bytes(b"one deterministic take")
    problems, _ = gpu_bench.check_run(p, out)
    assert any("different settings, the same audio" in x for x in problems)
