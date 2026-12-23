"""Orphan sweep for local storage (D-053). Dry run by default: nothing is deleted.

    cd apps/api
    python -m uv run python scripts/storage_sweep.py                 # report + write a plan file
    python -m uv run python scripts/storage_sweep.py --apply PLAN    # remove what the plan lists

The dry run prints what could be removed and why, and writes a plan file (default under
data/sweeps/, gitignored). Read it; delete entries for anything you want to keep. --apply then
removes only the plan's items, re-checking each one first (an item that no longer qualifies is
skipped and reported). The plan records which storage folder it was made for, and --apply
refuses a plan made for a different folder.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from omu.config import get_settings
from omu.db.session import get_sessionmaker
from omu.services import sweep

REPO = Path(__file__).resolve().parents[3]


def _mb(n: int | None) -> str:
    return "?" if n is None else f"{n / 1024**2:.1f} MB"


def dry_run(root: Path, plan_out: Path) -> None:
    items = asyncio.run(sweep.find(get_sessionmaker(), root, get_settings().gpu_spool_dir))
    print(f"Storage folder: {root}")
    if not items:
        print("Nothing to sweep.")
        return
    for category in ("orphan_file", "stale_upload", "failed_run_audio", "gpu_spool"):
        group = [i for i in items if i.category == category]
        if group:
            total = sum(i.size_bytes or 0 for i in group)
            print(f"\n{category}: {len(group)} item(s), {_mb(total)}")
            for i in group:
                print(f"  {i.path}  {_mb(i.size_bytes)}  ({i.reason})")
    plan_out.parent.mkdir(parents=True, exist_ok=True)
    plan = {
        "made_at": datetime.now(UTC).isoformat(),
        "storage_root": str(root.resolve()),
        "items": [i.to_json() for i in items],
    }
    plan_out.write_text(json.dumps(plan, indent=2), encoding="utf-8")
    total = sum(i.size_bytes or 0 for i in items)
    print(f"\nNothing was deleted. {len(items)} item(s), {_mb(total)} in total.")
    print(f"Plan written to {plan_out}. To remove them: --apply {plan_out}")


def apply(root: Path, plan_path: Path) -> int:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if Path(plan["storage_root"]).resolve() != root.resolve():
        print(f"Refusing: the plan was made for {plan['storage_root']}, not {root}.")
        return 2
    items = [sweep.SweepItem.from_json(i) for i in plan["items"]]
    spool = get_settings().gpu_spool_dir
    result = asyncio.run(sweep.apply(get_sessionmaker(), root, items, spool))
    for item in result.removed:
        print(f"removed  {item.path}  {_mb(item.size_bytes)}")
    for item, why in result.skipped:
        print(f"skipped  {item.path}  ({why})")
    removed, skipped = len(result.removed), len(result.skipped)
    print(f"\nRemoved {removed}, skipped {skipped}, freed {_mb(result.freed_bytes)}.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--apply", type=Path, metavar="PLAN", help="remove the items in this plan")
    parser.add_argument("--plan-out", type=Path, help="where the dry run writes its plan")
    args = parser.parse_args()
    root = get_settings().local_storage_dir
    if args.apply:
        return apply(root, args.apply)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dry_run(root, args.plan_out or REPO / "data" / "sweeps" / f"sweep-{stamp}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
