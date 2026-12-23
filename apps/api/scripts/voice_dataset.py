"""Check or prepare the owner's voice recordings (D-159). No GPU, no network.

    python -m uv run python scripts/voice_dataset.py check FOLDER
    python -m uv run python scripts/voice_dataset.py prepare FOLDER OUT [--sr 44100]

`check` prints one line per file (level, noise, clipping, sung range) and a result. `prepare` cuts
the files that pass into mono clips of 1 to 30 s at silences, for training. Only the owner's own
voice belongs in FOLDER (docs/VOICE-CONVERSION.md).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omu import voice_dataset as vd


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("command", choices=["check", "prepare"])
    ap.add_argument("folder")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--sr", type=int, default=44_100)
    a = ap.parse_args()
    folder = Path(a.folder)
    if not folder.is_dir():
        print(f"Not a folder: {folder}")
        return 1
    rep = vd.check_folder(folder)
    print(vd.render(rep))
    if a.command == "check":
        return 1 if rep.convert or any(r.verdict == "fail" for r in rep.files) else 0
    if not a.out:
        ap.error("prepare needs an OUT folder")
    good = [
        folder / r.name for r in rep.files if r.verdict != "fail" and not r.name.startswith("room_")
    ]
    clips = vd.prepare(good, Path(a.out), sr=a.sr)
    print(f"{len(clips)} clips written to {a.out} from {len(good)} files (failed files left out)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
