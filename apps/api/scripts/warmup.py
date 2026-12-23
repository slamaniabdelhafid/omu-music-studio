"""Warm the audio code's compiled kernels after a deploy (D-102): `python scripts/warmup.py`.

librosa compiles pYIN (hum ideas) and its analysis kernels with numba on first use and caches
the result on disk (`cache=True`), next to the installed package. Without this, the first hum
after a deploy waited about 100 s on the owner's PC (D-095); measured afterwards, a fresh
process with the cache present took 3.3 s. Runs on generated audio only: nothing is read,
written to the database, or sent anywhere. Exit 0 on success, 1 (with the reason) on failure;
deploy.sh treats a failure as a warning, never as a failed deploy.
"""

from __future__ import annotations

import sys
import time


def main() -> int:
    started = time.monotonic()
    try:
        from omu.melody import track_notes
        from omu.providers.dsp import analyze_sync
        from omu.testaudio import Note, Section, SongSpec, render_hum, render_song, wav_bytes

        notes = track_notes(render_hum([Note(60, 0.1, 0.4), Note(64, 0.6, 0.4)]))
        hum_s = time.monotonic() - started
        analyze_sync(
            wav_bytes(render_song(SongSpec(120, "C", "major", [Section("a", 12, [1, 4])])))
        )
    except Exception as exc:  # report, don't crash the deploy
        print(f"warm-up failed: {exc}", file=sys.stderr)
        return 1
    total = time.monotonic() - started
    heard = " ".join(n.name for n in notes)
    print(f"warm-up done in {total:.1f} s (pitch tracker {hum_s:.1f} s; heard {heard})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
