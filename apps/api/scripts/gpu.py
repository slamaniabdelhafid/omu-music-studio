"""The rented GPU pod: status, start, stop, spend (D-059, D-065).

    cd apps/api
    python -m uv run python scripts/gpu.py status   # pod state, this session, spend vs the cap
    python -m uv run python scripts/gpu.py start    # asks first; refuses past $15 or the $20 cap
    python -m uv run python scripts/gpu.py stop
    python -m uv run python scripts/gpu.py health   # the GPU service's CUDA check, models, queue
    python -m uv run python scripts/gpu.py smoke    # one 10-second test take through the GPU
    python -m uv run python scripts/gpu.py preflight [--stage gpu]  # local, read-only checks

A whole GPU session in two commands (D-116), on the server, as omu, from /srv/omu/apps/api:

    gpu.py session start --check     # read-only: stock and price for each GPU, creates nothing
    gpu.py session start             # asks, then creates, sets up and checks the GPU: "Ready"
    gpu.py session start --voice     # the same for voice work only: no ACE-Step, no songs (D-203)
    gpu.py session status            # where the session stands (also after a closed terminal)
    gpu.py session end [--force]     # terminates, checks it's gone, puts .env back to mock

Records for spend that RunPod's API doesn't give (D-065; none of these contacts RunPod):

    gpu.py volume omu-models --gb 50 --dc EU-RO-1 --created 2026-10-18T19:00Z
    gpu.py volume omu-models --deleted 2026-10-20T19:05Z
    gpu.py pod q41zd02gl2rp5j --created 2026-10-20T17:09Z --terminated 2026-10-20T18:40Z
    gpu.py reconcile --credit-start 15 --credit-left 14.38 --as-of 2026-10-20T19:00Z

Fixed-seed A/B takes through the GPU service, during a session (D-146; never contacts RunPod):

    gpu.py bench scripts/bench_plans/<your-plan>.json --dry-run   # the jobs and an estimate
    gpu.py bench scripts/bench_plans/<your-plan>.json --yes       # run it, in the background
    gpu.py bench --status                                          # is one running? its log
    (--foreground keeps it in this window; one bench at a time, gpu.py or voice.py, D-173)

status/start/stop need RUNPOD_API_KEY and RUNPOD_POD_ID; health/smoke need ACE_STEP_BASE_URL and
ACE_STEP_API_KEY and never contact RunPod; preflight contacts nothing at all. Keys are checked
by presence, never printed. Every session is recorded in the gpu_sessions table with its start,
stop, rate and cost.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omu.config import Settings, get_settings
from omu.db.session import get_sessionmaker
from omu.providers.gpu import GpuJobFailed, GpuUnavailable
from omu.providers.runpod import RunPodClient, RunPodError
from omu.services import gpu_control

REPO = Path(__file__).resolve().parents[3]


def ask(question: str) -> bool:
    return input(question).strip().lower() == "start"


def when(text: str) -> datetime:
    """An ISO time; one without a zone is taken as UTC."""
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def records(args: argparse.Namespace) -> gpu_control.Outcome:
    settings = get_settings()
    async with get_sessionmaker()() as s:
        if args.command == "volume":
            return await gpu_control.record_volume(
                s,
                settings,
                args.name,
                size_gb=args.gb,
                data_center=args.dc,
                created=args.created,
                deleted=args.deleted,
                rate=args.rate,
                note=args.note,
            )
        if args.command == "pod":
            return await gpu_control.record_pod(
                s,
                settings,
                args.name,
                created=args.created,
                terminated=args.terminated,
                note=args.note,
            )
        return await gpu_control.reconcile(
            s,
            settings,
            credit_start=args.credit_start,
            credit_left=args.credit_left,
            as_of=args.as_of or datetime.now(UTC),
            note=args.note,
        )


async def unknown_charges(settings: Settings) -> tuple[str, ...] | None:
    """Charges OMU can't price yet (D-115, Q3); None when the database can't be read, which
    preflight reports instead of passing silently."""
    from omu.services.gpu_spend import spend

    try:
        async with get_sessionmaker()() as s:
            return (await spend(s, settings)).unknown
    except Exception:  # preflight still runs without the local database
        return None


async def main(command: str, stage: str = "before") -> int:
    settings = get_settings()
    if command == "preflight":
        from omu.services.preflight import preflight

        report = preflight(
            settings, REPO / ".env", stage=stage, unknown_charges=await unknown_charges(settings)
        )
        print("\n".join(report.lines()))
        return 1 if report.fail else 0
    runpod = RunPodClient(settings.runpod_api_key.get_secret_value())
    async with get_sessionmaker()() as s:
        try:
            if command == "health":
                now = datetime.now(UTC)
                out = await gpu_control.health(
                    settings, guard=lambda st: gpu_control.guard_idle(s, settings, st, now), now=now
                )
            elif command == "smoke":
                out = await gpu_control.smoke(settings)
            elif command == "start":
                out = await gpu_control.start(s, settings, runpod, ask)
            elif command == "stop":
                out = await gpu_control.stop(s, settings, runpod)
            else:
                out = await gpu_control.status(s, settings, runpod)
        except RunPodError as exc:
            print(f"RunPod: {exc}")
            return 1
        except (GpuJobFailed, GpuUnavailable) as exc:  # e.g. the pod is stopped
            print(f"GPU service: {exc}")
            return 1
    print("\n".join(out.lines))
    return out.code


def session_deps(settings: Settings) -> Any:
    """The real parts behind `gpu.py session` (tests use fakes; D-116)."""
    import subprocess

    import httpx

    from omu.services import gpu_session, restarts
    from omu.services.gpu_spend import gpu_work, open_session, record_stop, spend

    class Checks:
        async def health(self, st: Settings) -> gpu_control.Outcome:
            return await gpu_control.health(st)

        async def smoke(self, st: Settings) -> gpu_control.Outcome:
            return await gpu_control.smoke(st)

        async def transcribe(self, st: Settings) -> gpu_control.Outcome:
            return await gpu_control.transcribe_check(st)

    def code() -> bytes:
        # The GPU code of this server's checkout (what was deployed), as a zip.
        return subprocess.run(  # noqa: S603
            ["/usr/bin/git", "-C", str(REPO), "archive", "--format=zip", "HEAD:apps/gpu"],
            check=True,
            capture_output=True,
        ).stdout

    async def money() -> tuple[float, tuple[str, ...]]:
        async with get_sessionmaker()() as s:
            sp = await spend(s, settings)
        return sp.total, sp.unknown

    async def song_active() -> bool:
        async with get_sessionmaker()() as s:
            return (await gpu_work(s)).active

    async def record_end(pod_id: str, now: datetime) -> None:
        from sqlalchemy import select

        from omu.db.models import GpuPod

        async with get_sessionmaker()() as s:
            if (sess := await open_session(s, pod_id)) is not None:
                record_stop(sess, now, "session_end")
            pod = await s.scalar(select(GpuPod).where(GpuPod.pod_id == pod_id))
            if pod is None:
                s.add(
                    GpuPod(
                        pod_id=pod_id,
                        created_on=now,  # unknown here; session start records it since D-168
                        terminated_on=now,
                        notes="recorded by session end (creation time unknown)",
                    )
                )
            elif pod.terminated_on is None:
                pod.terminated_on = now
                pod.notes = f"{pod.notes or ''} | terminated by session end"
            await s.commit()

    async def record_created(pod_id: str, created: datetime, rate: float) -> None:
        async with get_sessionmaker()() as s:
            await gpu_control.record_created(s, pod_id, created, rate)

    return gpu_session.Deps(
        settings=settings,
        runpod=RunPodClient(settings.runpod_api_key.get_secret_value()),
        checks=Checks(),
        restart=restarts.restart,
        pod_http=lambda url: httpx.AsyncClient(base_url=url, timeout=60.0),
        code=code,
        bootstrap=lambda: (REPO / "apps" / "gpu" / "bootstrap.py").read_bytes(),
        spend=money,
        song_active=song_active,
        record_end=record_end,
        record_created=record_created,
    )


async def session(args: argparse.Namespace) -> int:
    from omu.services import gpu_session

    settings = get_settings()
    cfg = gpu_session.Config(
        env_path=REPO / ".env",
        state_path=REPO / "data" / "gpu-session.json",
        gpus=tuple(g.strip() for g in args.gpus.split(","))
        if args.gpus
        else gpu_session.DEFAULT_GPUS,
        cloud="COMMUNITY" if args.cloud == "community" else "SECURE",
        max_price=args.max_price,
        idle_minutes=args.idle,
        smoke=not args.no_smoke,
        voice=args.voice,
        transcribe_check=not args.no_transcribe_check,
    )
    deps = session_deps(settings)
    try:
        if args.name == "start" and args.check:
            return await gpu_session.check(cfg, deps)
        if args.name == "start":
            return await gpu_session.start(cfg, deps)
        if args.name == "end":
            return await gpu_session.end(cfg, deps, force=args.force)
        return await gpu_session.status(cfg, deps)
    except RunPodError as exc:
        print(f"RunPod: {exc}")
        print(f"Where things stand: {gpu_session.CMD} session status")
        return 1


BENCH_LOCK = REPO / "data" / "bench.lock"  # one bench at a time, gpu.py or voice.py (D-173)


async def bench(args: argparse.Namespace) -> int:
    """D-146: fixed-seed A/B takes through omu-gpu. Dry run by default."""
    from omu.services import bench_runner, gpu_bench

    if args.status:
        print("\n".join(bench_runner.status(BENCH_LOCK)))
        return 0
    if not args.name:
        print("bench needs a plan file (or --status)")
        return 1

    text = await asyncio.to_thread(Path(args.name).read_text, encoding="utf-8")
    plan = gpu_bench.Plan.model_validate_json(text)
    if any(a.reference_asset_id for t in plan.tests for a in t.arms):
        settings = get_settings()
        if settings.storage_provider != "local":
            print("Not run: reference_asset_id needs STORAGE_PROVIDER=local")
            return 1
        try:
            async with get_sessionmaker()() as s:  # read-only: one lookup per asset
                root = settings.local_storage_dir
                plan = await gpu_bench.resolve_reference_assets(
                    plan, lambda aid: gpu_bench.reference_asset_path(s, root, aid)
                )
        except gpu_bench.BenchError as exc:
            print(f"Not run: {exc}")
            return 1
        for t in plan.tests:
            for a in t.arms:
                if a.reference_asset_id:
                    here = await asyncio.to_thread(Path(a.reference_file or "").is_file)
                    print(
                        f"test {t.id}, arm {a.name}: asset {a.reference_asset_id} -> "
                        f"{a.reference_file} ({'found' if here else 'MISSING'})"
                    )
    if args.check_run:  # read-only: a finished run's folder (D-169)
        problems, summary = await asyncio.to_thread(gpu_bench.check_run, plan, Path(args.check_run))
        print("\n".join(summary))
        print(
            "\n".join(f"PROBLEM: {x}" for x in problems) or "Check passed: nothing doubled or lost."
        )
        return 1 if problems else 0
    for line in gpu_bench.estimate(plan, usd_per_hour=args.usd_per_hour):
        print(line)
    if missing := gpu_bench.placeholders(plan):
        print(
            f"Still to fill in or check ({gpu_bench.PLACEHOLDER} or a draft): {', '.join(missing)}"
        )
    for f in await asyncio.to_thread(gpu_bench.missing_files, plan):
        print(f"MISSING: reference file {f} (copy it to the server before the session)")
    if args.dry_run or not args.yes:
        print("Dry run: nothing was sent. Add --yes to run it during a GPU session.")
        return 0
    settings = get_settings()
    if problems := gpu_control.not_ready_for_gpu(settings):
        print("\n".join(problems))
        return 1
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) if args.out else REPO / "data" / "bench" / f"{plan.name}-{stamp}"
    if not args.foreground:  # S2: a dropped SSH window killed the bench (D-173)
        try:
            lines = bench_runner.background(BENCH_LOCK, __file__, sys.argv[1:], out)
        except bench_runner.BenchBusy as exc:
            print(exc)
            return 1
        print("\n".join(lines))
        return 0
    try:
        note = bench_runner.acquire(
            BENCH_LOCK, pid=os.getpid(), command=" ".join(sys.argv[1:]), log=out / "bench.log"
        )
    except bench_runner.BenchBusy as exc:
        print(exc)
        return 1
    if note:
        print(note)
    gpu = gpu_control.gpu_client(settings)
    try:
        rows = await gpu_bench.run(plan, gpu, out, max_minutes=args.max_minutes, say=print)
    except gpu_bench.BenchError as exc:
        print(f"Not run: {exc}")
        return 1
    finally:
        bench_runner.release(BENCH_LOCK, pid=os.getpid())
    failed = [r for r in rows if r.error]
    print(
        f"{len(rows) - len(failed)} takes done, {len(failed)} failed. Results: {out / 'results.csv'}"
    )
    print(f"Blind listening: {out / 'listen'} (the key is listen/key.csv; open it after listening)")
    return 1 if failed else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "command",
        choices=[
            "status",
            "start",
            "stop",
            "spend",
            "health",
            "smoke",
            "preflight",
            "volume",
            "pod",
            "reconcile",
            "session",
            "bench",
        ],
    )
    parser.add_argument(
        "name", nargs="?", help="volume: its name; pod: its id; session: start | status | end"
    )
    parser.add_argument("--check", action="store_true", help="session start: read-only check")
    parser.add_argument("--force", action="store_true", help="session end: even mid-song")
    parser.add_argument("--idle", type=int, help="session start: idle minutes for this session")
    parser.add_argument("--gpus", help="session start: GPU ids in order, comma-separated")
    parser.add_argument("--max-price", type=float, default=1.00, help="session start: $/h max")
    parser.add_argument("--cloud", choices=["secure", "community"], default="secure")
    parser.add_argument("--no-smoke", action="store_true", help="session start: skip the smoke")
    parser.add_argument(
        "--no-transcribe-check",
        action="store_true",
        help="session start: skip the transcription check (keeps Whisper's ~4 GB free; D-203)",
    )
    parser.add_argument(
        "--voice",
        action="store_true",
        help="session start: voice work only (no ACE-Step on the pod, no songs; D-203)",
    )
    parser.add_argument(
        "--stage",
        choices=["before", "gpu"],
        default="before",
        help="preflight: 'before' = runbook Steps 0-6 (GPU switches on mock), 'gpu' = from Step 7",
    )
    parser.add_argument("--gb", type=float, help="volume: size in GB")
    parser.add_argument("--dc", help="volume: data centre, e.g. EU-RO-1")
    parser.add_argument("--rate", type=float, help="volume: USD per GB-month (default 0.07)")
    parser.add_argument("--created", type=when, help="volume/pod: creation time (UTC)")
    parser.add_argument("--deleted", type=when, help="volume: deletion time (UTC)")
    parser.add_argument("--terminated", type=when, help="pod: termination time (UTC)")
    parser.add_argument("--credit-start", type=float, help="reconcile: prepaid credit before")
    parser.add_argument("--credit-left", type=float, help="reconcile: credit left now")
    parser.add_argument("--as-of", type=when, help="reconcile: when the billing page was read")
    parser.add_argument("--note", help="a note stored with the record")
    parser.add_argument("--dry-run", action="store_true", help="bench: list the jobs only")
    parser.add_argument("--check-run", help="bench: check a finished run's folder (read-only)")
    parser.add_argument(
        "--yes", action="store_true", help="bench: run it (uses the GPU), in the background"
    )
    parser.add_argument(
        "--foreground", action="store_true", help="bench: run in this window (stops with it)"
    )
    parser.add_argument("--status", action="store_true", help="bench: is one running, and where")
    parser.add_argument("--out", help="bench: results folder (default data/bench/<plan>-<time>)")
    parser.add_argument("--max-minutes", type=float, default=120, help="bench: time box")
    parser.add_argument("--usd-per-hour", type=float, default=0.90, help="bench: for the estimate")
    args = parser.parse_args()
    if args.command == "session":
        if args.name not in ("start", "status", "end"):
            parser.error("session needs start, status or end")
        if args.max_price <= 0:
            parser.error("--max-price must be more than 0")
        if args.idle is not None and args.idle < 1:  # Settings would refuse it: nothing would run
            parser.error("--idle must be 1 or more")
        try:
            sys.exit(asyncio.run(session(args)))
        except KeyboardInterrupt:
            print("\nStopped by you. If a pod was created, it is still running and the guard")
            print("watches it. Continue: gpu.py session start   or end it: gpu.py session end")
            sys.exit(130)
    if args.command == "bench":
        if not args.name and not args.status:
            parser.error("bench needs a plan file (or --status)")
        sys.exit(asyncio.run(bench(args)))
    if args.command in ("volume", "pod", "reconcile"):
        if args.command != "reconcile" and not args.name:
            parser.error(f"{args.command} needs a name")
        if args.command == "reconcile" and (args.credit_start is None or args.credit_left is None):
            parser.error("reconcile needs --credit-start and --credit-left")
        result = asyncio.run(records(args))
        print("\n".join(result.lines))
        sys.exit(result.code)
    sys.exit(asyncio.run(main(args.command, args.stage)))
