"""The owner's voice profiles for conversion (D-162). Run on the server, as omu, from
/srv/omu/apps/api (on the PC: `python -m uv run python scripts/voice.py ...` from apps/api):

    ~/.local/bin/uv run python scripts/voice.py list
    ~/.local/bin/uv run python scripts/voice.py register "My voice" --converter applio --model voice_model.zip
    ~/.local/bin/uv run python scripts/voice.py register "My voice 0-shot" --converter seedvc --target clip.wav
    ~/.local/bin/uv run python scripts/voice.py train "My voice" --trainer applio --recordings FOLDER
    ~/.local/bin/uv run python scripts/voice.py train "My voice" --trainer applio --recordings FOLDER --yes

    ~/.local/bin/uv run python scripts/voice.py bench scripts/bench_plans/<your-plan>.json
    ~/.local/bin/uv run python scripts/voice.py bench scripts/bench_plans/<your-plan>.json --yes
    ~/.local/bin/uv run python scripts/voice.py bench --status

`--yes` runs the bench in the background with a log in its run folder (a dropped SSH window doesn't
stop it); one bench at a time, voice.py or gpu.py; `--foreground` keeps it in the window (D-173).

`bench` (GPU session S3, D-163) needs no database: separate, train, convert with every arm,
clean up, and write blind listening copies to data/voice-bench/. Without --yes it checks the plan
and the files and uses no GPU.

    ~/.local/bin/uv run python scripts/voice.py setup applio      # S4: install the chosen tool

`setup` installs voice tools on the running pod (the separator always), up to 45 min; songs made
in the owner's voice need it once per session.

`train` without --yes is a dry run: it checks the recordings and builds the training zip, and
uses no GPU. With --yes it needs VOICE_PROVIDER=gpu and a GPU session answering healthy; it
trains under the time cap (--max-minutes, default 90) and registers the result. Only the
owner's own voice: never register or train on anyone else's recordings.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select

from omu import voice_dataset as vd
from omu.config import get_settings
from omu.db.models import VoiceProfile, Workspace
from omu.db.session import get_sessionmaker
from omu.services import voices

# The repository's data/ folder: never in git (.gitignore), on the server /srv/omu/data.
DATA = Path(__file__).resolve().parents[3] / "data"


def default_keep(name: str) -> Path:
    """Where `train` keeps the model: data/voice-models/<name>.zip, never the working folder
    (a model left in apps/api could be committed by a later `git add -A`)."""
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in name).strip("-") or "voice"
    return DATA / "voice-models" / f"{safe}.zip"


def write_private(path: Path, data: bytes) -> None:
    """Write a file only its owner can read (the folder too, when this creates it)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


async def _workspace(given: str | None) -> uuid.UUID:
    if given:
        return uuid.UUID(given)
    settings = get_settings()
    if settings.local_owner_workspace_id:
        return uuid.UUID(str(settings.local_owner_workspace_id))
    async with get_sessionmaker()() as s:
        ids = (await s.scalars(select(Workspace.id).limit(2))).all()
    if len(ids) != 1:
        raise SystemExit("More than one workspace (or none): pass --workspace ID")
    return ids[0]


async def cmd_list() -> int:
    async with get_sessionmaker()() as s:
        rows = (await s.scalars(select(VoiceProfile).order_by(VoiceProfile.created_at))).all()
    print(f"{len(rows)} voice profile(s)")
    for r in rows:
        kind = r.converter or ("lora" if r.lora_asset_id else "none")
        print(
            f"  {r.id}  {r.status.value:8}  {kind:9}  {r.name}"
            f"  model={r.model_asset_id or '-'}  clip={r.target_asset_id or '-'}"
            f"  settings={json.dumps(r.settings or {})}"
        )
    return 0


def _settings(raw: str | None) -> dict[str, object]:
    data = json.loads(raw) if raw else {}
    if not isinstance(data, dict):
        raise SystemExit("--settings must be a JSON object, for example '{\"pitch\": -2}'")
    return data


async def _register(a: argparse.Namespace, model: bytes | None) -> int:
    from omu.providers.registry import build_providers

    target = a.target_bytes
    ws = await _workspace(a.workspace)
    providers = build_providers(get_settings())
    try:
        async with get_sessionmaker()() as s, s.begin():
            profile = await voices.register(
                s, providers, ws, name=a.name, converter=a.converter, model=model,
                target=target, settings=_settings(a.settings),
            )  # fmt: skip
    except voices.InvalidVoice as exc:
        print(f"Refused: {exc}")
        return 1
    print(f"Registered {a.name!r} ({a.converter}): {profile.id}")
    return 0


async def cmd_register(a: argparse.Namespace) -> int:
    return await _register(a, a.model_bytes)


async def cmd_train(a: argparse.Namespace) -> int:
    settings = get_settings()
    try:
        data, used = await asyncio.to_thread(vd.dataset_zip, Path(a.recordings))
    except ValueError as exc:
        print(f"Refused: {exc}")
        return 1
    print(f"Training zip: {len(data) / 1e6:.1f} MB from {len(used)} take(s): {', '.join(used)}")
    if a.trainer == "seedvc" and not a.target:
        print("Refused: Seed-VC also needs --target (a 3-30 s clip of your voice) to convert.")
        return 1
    if not a.yes:
        print(
            f"Dry run: no GPU used. Add --yes to train ({a.trainer}, at most {a.max_minutes} min)."
        )
        return 0
    if settings.voice_provider != "gpu":
        print("Refused: VOICE_PROVIDER is not gpu. Start a GPU session first.")
        return 1
    from omu.providers.registry import build_providers
    from omu.services import gpu_control

    try:
        ok = (await gpu_control.health(settings)).code == 0
    except Exception:
        ok = False
    if not ok:
        print("Refused: the GPU service doesn't answer healthy. Check: gpu.py health")
        return 1
    voice = build_providers(settings).voice
    assert voice is not None
    train_settings = {**_settings(a.train_settings), "max_minutes": a.max_minutes}
    print(f"Training with {a.trainer} (at most {a.max_minutes} min of GPU time)...")
    trained = await voice.train(data, trainer=a.trainer, settings=train_settings)
    print(f"Trained: {json.dumps(trained.report)}")
    keep = Path(a.keep) if a.keep else default_keep(a.name)
    await asyncio.to_thread(write_private, keep, trained.model)
    print(f"A copy of the model is in {keep} (keep it private: it is your voice).")
    a.converter = a.trainer
    return await _register(a, trained.model)


REPO = Path(__file__).resolve().parents[3]


def _missing(plan: Any) -> list[str]:
    files = [*plan.songs.values(), *([plan.target] if plan.target else [])]
    missing = [f for f in files if not Path(f).is_file()]
    if plan.recordings and not Path(plan.recordings).is_dir():
        missing.append(plan.recordings)
    return missing


async def cmd_setup(a: argparse.Namespace) -> int:
    from omu.services import gpu_control

    settings = get_settings()
    if problems := gpu_control.not_ready_for_gpu(settings):
        print(chr(10).join(problems))
        return 1
    voice = build_voice(settings)
    tools = ["separator", *[t for t in a.tools if t != "separator"]]
    print(f"Installing on the pod: {', '.join(tools)} (up to 45 min)...", flush=True)
    setup = await voice.install(tools)
    print(json.dumps(setup.status))
    for tool, why in setup.reasons.items():
        print(f"  {tool} failed: {why}")
    if setup.log:  # the install log, kept on the server too (D-203): no voice in it
        from datetime import UTC, datetime

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        keep = DATA / "voice-setup" / f"setup-{stamp}.log"
        await asyncio.to_thread(write_private, keep, setup.log)
        print(f"Install log: {keep}")
    return 0 if all(v == "ok" for v in setup.status.values()) else 1


def build_voice(settings: Any) -> Any:
    from omu.providers.voice import GpuVoiceConverter
    from omu.services import gpu_control

    return GpuVoiceConverter(gpu_control.gpu_client(settings))


async def cmd_bench(a: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from omu.services import bench_runner, gpu_control
    from omu.services import voice_bench as vb

    lock = REPO / "data" / "bench.lock"  # shared with gpu.py bench: one GPU, one bench (D-173)
    if a.status:
        print("\n".join(bench_runner.status(lock)))
        return 0
    if not a.plan:
        print("bench needs a plan file (or --status)")
        return 1
    try:
        plan = vb.Plan.model_validate_json(await asyncio.to_thread(Path(a.plan).read_text))
    except ValueError as exc:
        print(f"Refused: the plan is not valid: {exc}")
        return 1
    for line in vb.describe(plan, usd_per_hour=a.usd_per_hour):
        print(line)
    missing = await asyncio.to_thread(_missing, plan)
    if missing:
        print("Missing (copy them to the server first): " + ", ".join(missing))
        return 1
    dataset_bytes = None
    if plan.recordings and plan.train:
        try:
            data, used = await asyncio.to_thread(vd.dataset_zip, Path(plan.recordings))
        except ValueError as exc:
            print(f"Refused: {exc}")
            return 1
        dataset_bytes = len(data)
        print(f"Recordings for training: {len(used)} take(s) pass the check.")
    # Before any GPU time (S3, D-203): a file the pod refuses for its size stops the bench here.
    if too_big := await asyncio.to_thread(vb.size_problems, plan, dataset_bytes):
        print("Refused, too large for the pod (nothing was sent):")
        print(chr(10).join(f"  {p}" for p in too_big))
        return 1
    print(
        f"Sizes: every file is within the pod's limits ({vb.mb(vb.MAX_AUDIO_BYTES)} per audio file)."
    )
    if not a.yes:
        print(f"Dry run: no GPU used. Add --yes to run it (time box {a.max_minutes:g} min).")
        return 0
    settings = get_settings()
    if problems := gpu_control.not_ready_for_gpu(settings):
        print(chr(10).join(problems))
        return 1
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = Path(a.out) if a.out else REPO / "data" / "voice-bench" / f"{plan.name}-{stamp}"
    if not a.foreground:  # S2: a dropped SSH window killed the bench (D-173)
        try:
            print("\n".join(bench_runner.background(lock, __file__, sys.argv[1:], out)))
        except bench_runner.BenchBusy as exc:
            print(exc)
            return 1
        return 0
    try:
        note = bench_runner.acquire(
            lock, pid=os.getpid(), command=" ".join(sys.argv[1:]), log=out / "bench.log"
        )
    except bench_runner.BenchBusy as exc:
        print(exc)
        return 1
    if note:
        print(note)
    try:
        # say() lines reach bench.log as they happen, not in 8 KB blocks (S3, D-203)
        rows = await vb.run(
            plan, gpu_control.gpu_client(settings), out, max_minutes=a.max_minutes,
            say=lambda line: print(line, flush=True),
        )  # fmt: skip
    finally:
        bench_runner.release(lock, pid=os.getpid())
    failed = [r for r in rows if r.error]
    print(f"{len(rows) - len(failed)} conversions done, {len(failed)} failed.")
    print(f"Listen: {out / 'listen'} (fill in SHEET.md; open key.json only after).")
    return 1 if failed or not rows else 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="every voice profile")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("name")
    common.add_argument("--target", help="a 3-30 s WAV of your voice (Seed-VC, YingMusic)")
    common.add_argument("--settings", help="conversion settings as JSON, e.g. '{\"pitch\": -2}'")
    common.add_argument("--workspace", help="workspace id (default: the only one)")
    reg = sub.add_parser("register", parents=[common], help="add a profile from files")
    reg.add_argument("--converter", required=True, choices=voices.CONVERTERS)
    reg.add_argument("--model", help="the trained model zip (Applio; a fine-tuned Seed-VC)")
    tr = sub.add_parser("train", parents=[common], help="train from your recordings")
    tr.add_argument("--trainer", required=True, choices=("applio", "seedvc"))
    tr.add_argument(
        "--recordings", required=True, help="the folder `voice_dataset.py check` passed"
    )
    tr.add_argument("--max-minutes", type=int, default=90)
    tr.add_argument("--train-settings", help="training settings as JSON, e.g. '{\"epochs\": 300}'")
    tr.add_argument(
        "--keep", help="where to keep a copy of the model (default: data/voice-models/NAME.zip)"
    )
    tr.add_argument("--yes", action="store_true", help="really train (needs a GPU session)")
    bench = sub.add_parser("bench", help="the voice bake-off (S3); no database")
    bench.add_argument("plan", nargs="?")
    bench.add_argument(
        "--yes", action="store_true", help="really run it (needs a GPU session), in the background"
    )
    bench.add_argument(
        "--foreground", action="store_true", help="run in this window (stops with it)"
    )
    bench.add_argument("--status", action="store_true", help="is a bench running, and where")
    bench.add_argument("--out", help="results folder (default data/voice-bench/<plan>-<time>)")
    bench.add_argument("--max-minutes", type=float, default=120, help="time box for the run")
    bench.add_argument("--usd-per-hour", type=float, default=0.89, help="for the estimate")
    setup = sub.add_parser("setup", help="install voice tools on the running pod")
    setup.add_argument("tools", nargs="+", choices=("separator", "applio", "seedvc", "yingmusic"))
    a = ap.parse_args()
    if a.command == "setup":
        return asyncio.run(cmd_setup(a))
    if a.command == "bench":
        return asyncio.run(cmd_bench(a))
    # Files are read here, before the async part, and a missing one is named plainly.
    for opt in ("model", "target"):
        path = getattr(a, opt, None)
        if path and not Path(path).is_file():
            print(f"Refused: --{opt} {path} is not a file")
            return 1
        setattr(a, f"{opt}_bytes", Path(path).read_bytes() if path else None)
    if a.command == "train" and not Path(a.recordings).is_dir():
        print(f"Refused: --recordings {a.recordings} is not a folder")
        return 1
    run = {"list": lambda: cmd_list(), "register": lambda: cmd_register(a),
           "train": lambda: cmd_train(a)}[a.command]  # fmt: skip
    return asyncio.run(run())


if __name__ == "__main__":
    sys.exit(main())
