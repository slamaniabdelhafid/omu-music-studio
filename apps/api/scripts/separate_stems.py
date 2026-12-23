"""Give every song REAL stems during a GPU session (D-125). Run on the server, as omu, from
/srv/omu/apps/api, while a session is Ready:

    ~/.local/bin/uv run python scripts/separate_stems.py --dry-run     # the list; no GPU needed
    ~/.local/bin/uv run python scripts/separate_stems.py --yes         # separate them

Songs whose stems are already real (Demucs) are skipped, so running it again resumes. It refuses
unless SEPARATION_PROVIDER=demucs and the GPU service answers healthy, and stops at the first error.
The original audio (masters, takes, the old mock stems) is never changed or deleted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from omu.config import get_settings
from omu.db.session import get_sessionmaker
from omu.services import stem_batch

REPO = Path(__file__).resolve().parents[3]


def default_rate() -> float:
    """The session's price per hour from its progress file (D-116), else D-110's RTX 4090 price."""
    state = REPO / "data" / "gpu-session.json"
    try:
        return float(json.loads(state.read_text(encoding="utf-8"))["price_per_hr"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.90


async def main(args: argparse.Namespace) -> int:
    settings = get_settings()
    async with get_sessionmaker()() as s:
        p = await stem_batch.plan(s)
    minutes = sum((c.duration_s or 180) for c in p.todo) / 60
    print(f"Songs with real stems already (skipped): {len(p.real)}")
    if p.no_audio:
        print(f"Songs with no finished audio (skipped): {', '.join(p.no_audio)}")
    print(f"Songs to separate: {len(p.todo)} ({minutes:.1f} minutes of audio)")
    for c in p.todo:
        length = f"{c.duration_s:.0f} s" if c.duration_s else "length unknown"
        print(
            f"  - {c.title} (v{c.version_number}, {c.status} stems, from {c.source_label}, {length})"
        )
    todo = p.todo[: args.limit] if args.limit else p.todo
    if args.dry_run or not todo:
        print("Dry run: nothing was changed." if args.dry_run else "Nothing to do.")
        return 0

    if settings.separation_provider != "demucs":
        print(
            "Refused: SEPARATION_PROVIDER is not demucs. Start a GPU session first (session start)."
        )
        return 1
    from omu.providers.registry import build_providers
    from omu.services import gpu_control

    async def healthy() -> bool:
        try:
            return (await gpu_control.health(settings)).code == 0
        except Exception:
            return False

    if not await healthy():
        print("Refused: the GPU service doesn't answer healthy. Check: gpu.py health")
        return 1
    if not args.yes:
        print("Add --yes to separate them (it uses the running GPU session).")
        return 1
    providers = build_providers(settings)
    rate = args.rate if args.rate is not None else default_rate()
    print(f"Separating {len(todo)} song(s) at about ${rate:.2f}/h of pod time...")
    out = await stem_batch.run(
        get_sessionmaker(), providers, todo, rate_usd_per_hr=rate, healthy=healthy
    )
    print(
        f"Separated {len(out.done)} song(s) in {out.seconds / 60:.1f} min, "
        f"about ${out.cost_usd:.2f} of GPU time."
    )
    if out.failed:
        title, reason = out.failed
        print(f"Stopped at {title}: {reason}")
        print("Fix the cause, then run the same command again: finished songs are skipped.")
        return 1
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--dry-run", action="store_true", help="list the songs; change nothing; no GPU")
    ap.add_argument(
        "--yes", action="store_true", help="really separate (needs a ready GPU session)"
    )
    ap.add_argument("--limit", type=int, help="at most this many songs this time")
    ap.add_argument("--rate", type=float, help="pod price in USD per hour, for the estimate")
    a = ap.parse_args()
    if a.limit is not None and a.limit < 1:
        ap.error("--limit must be 1 or more")
    sys.exit(asyncio.run(main(a)))
