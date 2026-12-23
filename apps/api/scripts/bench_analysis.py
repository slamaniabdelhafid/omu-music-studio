"""Blind bench analysis (D-198): the owner's listening scores first, then the key.

Two steps, in this order:

1. ``lock``  -- reads only ``scores.csv`` (and the ``listen/`` folder, to see every file was
   scored). It never opens ``key.csv``. It writes ``scores.lock`` with the scores' SHA-256.
2. ``analyse`` -- needs ``scores.lock`` to match ``scores.csv`` (the scores were not changed after
   the key was opened), then joins scores to ``key.csv`` (and ``results.csv`` if given), pairs the
   two arms of each test by brief and seed, and applies the rule.

The rule (owner's, 2026-12-18): change a default only if the new setting wins at least 5 of 6,
3 of 3 or 4 of 4 pairs AND is ahead by at least 1 point on average. Any other number of pairs has
no rule: the verdict says "decide by hand". A tie is not a win.

``scores.csv`` columns: ``listen_file``, ``brief_fit``, ``words_clear``, ``artefacts``, optional
``notes``. Each score is a whole number 1-5 where 5 is best (for ``artefacts``, 5 = none heard).
A take's score is the mean of its three numbers. Standard library only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

SCORE_COLUMNS = ("brief_fit", "words_clear", "artefacts")
# pairs -> wins needed (the owner's rule); any other count has no rule.
WINS_NEEDED = {6: 5, 3: 3, 4: 4}
MIN_MEAN_LEAD = 1.0
AUDIO = {".flac", ".wav", ".mp3"}


class AnalysisError(ValueError):
    pass


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_scores(path: Path) -> dict[str, float]:
    """listen_file -> mean score. Rejects missing columns, out-of-range or repeated files."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in ("listen_file", *SCORE_COLUMNS) if c not in (reader.fieldnames or [])]
        if missing:
            raise AnalysisError(f"scores.csv is missing columns: {', '.join(missing)}")
        out: dict[str, float] = {}
        for n, row in enumerate(reader, start=2):
            name = (row["listen_file"] or "").strip()
            if not name:
                continue
            if name in out:
                raise AnalysisError(f"scores.csv line {n}: {name} is scored twice")
            vals = []
            for c in SCORE_COLUMNS:
                raw = (row[c] or "").strip()
                if not raw.isdigit() or not 1 <= int(raw) <= 5:
                    raise AnalysisError(
                        f"scores.csv line {n}: {c} must be a whole number 1-5, got {raw!r}"
                    )
                vals.append(int(raw))
            out[name] = sum(vals) / len(vals)
    if not out:
        raise AnalysisError("scores.csv has no scores")
    return out


def lock(scores_path: Path, listen_dir: Path | None) -> str:
    scores = read_scores(scores_path)
    if listen_dir is not None:
        files = {p.name for p in listen_dir.iterdir() if p.suffix.lower() in AUDIO}
        unscored = sorted(files - scores.keys())
        unknown = sorted(scores.keys() - files)
        if unscored:
            raise AnalysisError(f"{len(unscored)} files not scored yet: {', '.join(unscored[:5])}")
        if unknown:
            raise AnalysisError(f"scores.csv names files not in listen/: {', '.join(unknown[:5])}")
    digest = _sha(scores_path)
    scores_path.with_name("scores.lock").write_text(digest + "\n", encoding="utf-8")
    return f"{len(scores)} files scored; scores locked ({digest[:12]}). Now you may open key.csv."


@dataclass
class Verdict:
    test: str
    new: str
    old: str
    pairs: int
    wins: int
    losses: int
    ties: int
    mean_new: float
    mean_old: float
    change: bool | None  # None: no rule for this number of pairs
    reason: str


def _verdict(test: str, new: str, old: str, pairs: list[tuple[float, float]]) -> Verdict:
    wins = sum(1 for a, b in pairs if a > b)
    losses = sum(1 for a, b in pairs if a < b)
    n = len(pairs)
    mean_new = sum(a for a, _ in pairs) / n
    mean_old = sum(b for _, b in pairs) / n
    lead = mean_new - mean_old
    need = WINS_NEEDED.get(n)
    if need is None:
        return Verdict(
            test,
            new,
            old,
            n,
            wins,
            losses,
            n - wins - losses,
            mean_new,
            mean_old,
            None,
            f"{n} pairs: the rule covers 3, 4 or 6 pairs only; decide by hand",
        )
    ok_wins = wins >= need
    # Means of thirds (4.33 - 3.33) are 0.99999... in floating point: compare with a tolerance.
    ok_lead = lead >= MIN_MEAN_LEAD - 1e-9
    if ok_wins and ok_lead:
        reason = (
            f"wins {wins} of {n} (needs {need}) and leads by {lead:.2f} (needs {MIN_MEAN_LEAD:.0f})"
        )
    else:
        parts = []
        if not ok_wins:
            parts.append(f"wins {wins} of {n}, needs {need}")
        if not ok_lead:
            parts.append(f"leads by {lead:.2f}, needs {MIN_MEAN_LEAD:.0f}")
        reason = "; ".join(parts)
    return Verdict(
        test,
        new,
        old,
        n,
        wins,
        losses,
        n - wins - losses,
        mean_new,
        mean_old,
        ok_wins and ok_lead,
        reason,
    )


Arm = tuple[str, str]  # (test, arm)


def parse_pair(text: str) -> tuple[Arm, Arm]:
    """``--pair f:B-auto=f:A-controlled``: the new setting, then the default it is compared with."""
    try:
        new, old = text.split("=", 1)
        (nt, na), (ot, oa) = new.split(":", 1), old.split(":", 1)
    except ValueError:
        raise AnalysisError(f"--pair {text}: write it as TEST:NEW_ARM=TEST:DEFAULT_ARM") from None
    return (nt, na), (ot, oa)


def _line(new: str, old: str, v: Verdict) -> str:
    word = {
        True: f"CHANGE the default to {new}",
        False: f"KEEP the default ({old})",
        None: "DECIDE BY HAND",
    }[v.change]
    return f"  {new} vs {old}: {v.pairs} pairs, {v.wins} won, {v.losses} lost, {v.ties} tied; {word} ({v.reason})"


def analyse(
    scores_path: Path,
    key_path: Path,
    results_path: Path | None,
    new_arms: dict[str, str],
    pairs: Sequence[tuple[Arm, Arm]] = (),
) -> list[str]:
    lock_path = scores_path.with_name("scores.lock")
    if not lock_path.exists():
        raise AnalysisError(
            "no scores.lock: run `lock` on the finished scores before opening the key"
        )
    if lock_path.read_text(encoding="utf-8").strip() != _sha(scores_path):
        raise AnalysisError("scores.csv changed after it was locked: the blind order is broken")
    scores = read_scores(scores_path)
    with key_path.open(encoding="utf-8-sig", newline="") as f:
        key = list(csv.DictReader(f))
    keyed = {r["listen_file"] for r in key}
    if keyed != scores.keys():
        raise AnalysisError(
            f"scores and key differ: {len(keyed - scores.keys())} unscored, {len(scores.keys() - keyed)} not in the key"
        )
    gpu: dict[tuple[str, str, str, str], str] = {}
    if results_path is not None:
        with results_path.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                gpu[(r["test"], r["arm"], r["brief"], r["seed"])] = r.get("gpu_seconds", "")
    by_test: dict[str, dict[str, dict[tuple[str, str], float]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    for r in key:
        by_test[r["test"]][r["arm"]][(r["brief"], r["seed"])] = scores[r["listen_file"]]
    lines: list[str] = []
    for test in sorted(by_test):
        arms = by_test[test]
        lines.append(f"Test {test}:")
        for arm in sorted(arms):
            vals = list(arms[arm].values())
            secs = [
                float(gpu[(test, arm, b, s)]) for (b, s) in arms[arm] if gpu.get((test, arm, b, s))
            ]
            extra = f", GPU {sum(secs) / len(secs):.0f} s a take" if secs else ""
            lines.append(f"  {arm}: {len(vals)} takes, mean {sum(vals) / len(vals):.2f}{extra}")
        if len(arms) != 2:
            # Test c has one arm (compared with test a's default) and test f has four: the plan
            # says which pairs mean something, so they are named with --pair.
            lines.append(
                f"  {len(arms)} arm(s): name the comparison with --pair {test}:NEW=TEST:DEFAULT"
            )
            continue
        a, b = sorted(arms)
        common = sorted(arms[a].keys() & arms[b].keys())
        if not common:
            lines.append("  no brief and seed shared by both arms; no verdict")
            continue
        if test in new_arms:
            if new_arms[test] not in arms:
                raise AnalysisError(
                    f"--new {test}={new_arms[test]}: test {test} has arms {a} and {b}"
                )
            candidates = [new_arms[test]]
        else:
            # Which arm is the new setting is the plan's fact, not the file's: without --new,
            # give the verdict both ways and say so.
            lines.append(f"  (which arm is the new setting? name it with --new {test}=ARM)")
            candidates = [a, b]
        for new in candidates:
            old = a if new == b else b
            v = _verdict(test, new, old, [(arms[new][k], arms[old][k]) for k in common])
            lines.append(_line(new, old, v))
    if pairs:
        lines.append("Pairs you named (paired by brief and seed):")
    for (nt, na), (ot, oa) in pairs:
        for t, arm in ((nt, na), (ot, oa)):
            if arm not in by_test.get(t, {}):
                raise AnalysisError(f"--pair: no arm {arm} in test {t}")
        new_takes, old_takes = by_test[nt][na], by_test[ot][oa]
        common = sorted(new_takes.keys() & old_takes.keys())
        if not common:
            lines.append(f"  {nt}:{na} vs {ot}:{oa}: no brief and seed in common; no verdict")
            continue
        v = _verdict(nt, f"{nt}:{na}", f"{ot}:{oa}", [(new_takes[k], old_takes[k]) for k in common])
        lines.append(_line(f"{nt}:{na}", f"{ot}:{oa}", v))
    return lines


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("lock", help="step 1: check and lock the scores (never reads key.csv)")
    pl.add_argument("scores", type=Path)
    pl.add_argument("--listen", type=Path, help="the listen/ folder, to check every file is scored")
    pa = sub.add_parser(
        "analyse", help="step 2: join the locked scores to the key and apply the rule"
    )
    pa.add_argument("scores", type=Path)
    pa.add_argument("key", type=Path)
    pa.add_argument("--results", type=Path)
    pa.add_argument(
        "--new",
        action="append",
        default=[],
        metavar="TEST=ARM",
        help="which arm is the new setting",
    )
    pa.add_argument(
        "--pair",
        action="append",
        default=[],
        metavar="TEST:NEW=TEST:DEFAULT",
        help="compare two arms by brief and seed, e.g. c:batched=a:default or f:B-auto=f:A-controlled",
    )
    args = p.parse_args(argv)
    try:
        if args.cmd == "lock":
            print(lock(args.scores, args.listen))
        else:
            new = dict(x.split("=", 1) for x in args.new)
            pairs = [parse_pair(x) for x in args.pair]
            print("\n".join(analyse(args.scores, args.key, args.results, new, pairs)))
    except (AnalysisError, OSError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
