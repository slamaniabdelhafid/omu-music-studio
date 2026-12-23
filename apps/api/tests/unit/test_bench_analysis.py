"""The blind bench analysis (D-198), with fake files only."""

from __future__ import annotations

import csv
import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "bench_analysis.py"
_spec = importlib.util.spec_from_file_location("bench_analysis", _PATH)
assert _spec and _spec.loader
ba = importlib.util.module_from_spec(_spec)
sys.modules["bench_analysis"] = ba
_spec.loader.exec_module(ba)


def _write(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def _bench(
    tmp: Path, new_scores: list[int], old_scores: list[int], test: str = "a"
) -> tuple[Path, Path]:
    """One test, arms "old" and "new", one pair per brief and seed; one score for all 3 columns."""
    key_rows, score_rows = [], []
    listen = tmp / "listen"
    listen.mkdir(exist_ok=True)
    for i, (n, o) in enumerate(zip(new_scores, old_scores, strict=True)):
        for arm, s in (("new", n), ("old", o)):
            name = f"{test}{arm}{i}.flac"
            (listen / name).write_bytes(b"fake")
            key_rows.append([name, test, arm, f"brief{i}", 1])
            score_rows.append([name, s, s, s, ""])
    key = _write(listen / "key.csv", ["listen_file", "test", "arm", "brief", "seed"], key_rows)
    scores = _write(
        tmp / "scores.csv",
        ["listen_file", "brief_fit", "words_clear", "artefacts", "notes"],
        score_rows,
    )
    return scores, key


def test_lock_never_reads_the_key_and_needs_every_file(tmp_path: Path) -> None:
    scores, key = _bench(tmp_path, [4, 4, 4], [3, 3, 3])
    key.write_text("not,a,valid,key\n", encoding="utf-8")  # lock must not care
    assert "6 files scored" in ba.lock(scores, tmp_path / "listen")
    (tmp_path / "listen" / "extra.flac").write_bytes(b"x")
    with pytest.raises(ba.AnalysisError, match="not scored yet"):
        ba.lock(scores, tmp_path / "listen")


def test_analyse_refuses_without_lock_or_after_a_change(tmp_path: Path) -> None:
    scores, key = _bench(tmp_path, [5, 5, 5], [2, 2, 2])
    with pytest.raises(ba.AnalysisError, match=r"no scores\.lock"):
        ba.analyse(scores, key, None, {})
    ba.lock(scores, None)
    scores.write_text(
        scores.read_text(encoding="utf-8").replace(",5,5,5,", ",4,5,5,", 1), encoding="utf-8"
    )
    with pytest.raises(ba.AnalysisError, match="changed after it was locked"):
        ba.analyse(scores, key, None, {})


@pytest.mark.parametrize(
    ("new", "old", "word"),
    [
        ([5, 5, 5], [3, 3, 3], "CHANGE the default to new"),  # 3 of 3, lead 2
        ([4, 4, 3], [3, 3, 4], "KEEP the default"),  # 2 of 3
        ([5, 5, 5, 5, 5, 2], [3, 3, 3, 3, 3, 3], "CHANGE the default to new"),  # 5 of 6, lead 1.5
        ([5, 5, 5, 5, 2, 2], [3, 3, 3, 3, 3, 3], "KEEP the default"),  # 4 of 6
        ([4, 4, 4, 4], [3, 3, 3, 3], "CHANGE the default to new"),  # 4 of 4, lead exactly 1
        ([4, 4, 4, 3], [3, 3, 3, 3], "KEEP the default"),  # 3 of 4 (a tie is not a win)
        ([5, 5, 5, 5, 5], [1, 1, 1, 1, 1], "DECIDE BY HAND"),  # 5 pairs: no rule
    ],
)
def test_the_rule(tmp_path: Path, new: list[int], old: list[int], word: str) -> None:
    scores, key = _bench(tmp_path, new, old)
    ba.lock(scores, tmp_path / "listen")
    out = "\n".join(ba.analyse(scores, key, None, {"a": "new"}))
    assert word in out, out


def test_all_wins_but_small_lead_keeps(tmp_path: Path) -> None:
    # Per-column scores so the mean lead is under 1: new 4,4,4 vs old 4,4,3 -> lead 0.33 a take.
    listen = tmp_path / "listen"
    listen.mkdir()
    key_rows, rows = [], []
    for i in range(3):
        for arm, cols in (("new", (4, 4, 4)), ("old", (4, 4, 3))):
            name = f"{arm}{i}.flac"
            (listen / name).write_bytes(b"x")
            key_rows.append([name, "a", arm, f"b{i}", 7])
            rows.append([name, *cols, ""])
    key = _write(listen / "key.csv", ["listen_file", "test", "arm", "brief", "seed"], key_rows)
    scores = _write(
        tmp_path / "scores.csv",
        ["listen_file", "brief_fit", "words_clear", "artefacts", "notes"],
        rows,
    )
    ba.lock(scores, listen)
    out = "\n".join(ba.analyse(scores, key, None, {"a": "new"}))
    assert "3 won" in out and "KEEP the default" in out and "needs 1" in out, out


def test_new_arm_can_be_named_and_results_add_gpu_time(tmp_path: Path) -> None:
    scores, key = _bench(tmp_path, [2, 2, 2], [5, 5, 5])
    results = _write(
        tmp_path / "results.csv",
        ["test", "arm", "brief", "seed", "gpu_seconds"],
        [
            ["a", arm, f"brief{i}", 1, 40 if arm == "old" else 60]
            for i in range(3)
            for arm in ("new", "old")
        ],
    )
    ba.lock(scores, None)
    out = "\n".join(ba.analyse(scores, key, results, {"a": "old"}))
    assert (
        "old vs new" in out and "CHANGE the default to old" in out and "GPU 40 s a take" in out
    ), out


def test_a_lead_of_exactly_one_made_of_thirds_counts(tmp_path: Path) -> None:
    # Takes score (5, 4, 4) = 4.33 against (3, 3, 4) = 3.33: the lead is 1 point exactly.
    listen = tmp_path / "listen"
    listen.mkdir()
    key_rows, rows = [], []
    for i in range(3):
        for arm, cols in (("new", (5, 4, 4)), ("old", (3, 3, 4))):
            name = f"{arm}{i}.flac"
            (listen / name).write_bytes(b"x")
            key_rows.append([name, "c", arm, f"b{i}", 42])
            rows.append([name, *cols, ""])
    key = _write(listen / "key.csv", ["listen_file", "test", "arm", "brief", "seed"], key_rows)
    scores = _write(
        tmp_path / "scores.csv",
        ["listen_file", "brief_fit", "words_clear", "artefacts", "notes"],
        rows,
    )
    ba.lock(scores, listen)
    out = "\n".join(ba.analyse(scores, key, None, {"c": "new"}))
    assert "CHANGE the default to new" in out, out


def test_without_new_both_directions_are_shown(tmp_path: Path) -> None:
    scores, key = _bench(tmp_path, [5, 5, 5], [3, 3, 3])
    ba.lock(scores, None)
    out = "\n".join(ba.analyse(scores, key, None, {}))
    assert "name it with --new a=ARM" in out, out
    assert "CHANGE the default to new" in out and "KEEP the default (new)" in out, out


def test_named_pairs_cover_one_arm_and_four_arm_tests(tmp_path: Path) -> None:
    # Like the real bench: test c has one arm, compared with test a's default; test f has four.
    listen = tmp_path / "listen"
    listen.mkdir()
    key_rows, rows = [], []
    arms = {
        "a": {"default": 3, "cot-off": 3},
        "c": {"batched": 5},
        "f": {"A-controlled": 3, "A-no-tempo": 3, "B-auto": 5, "C-reference": 2},
    }
    for test, by_arm in arms.items():
        for arm, score in by_arm.items():
            for seed in (1, 2, 3):
                name = f"{test}-{arm}-{seed}.flac"
                (listen / name).write_bytes(b"x")
                key_rows.append([name, test, arm, "english", seed])
                rows.append([name, score, score, score, ""])
    key = _write(listen / "key.csv", ["listen_file", "test", "arm", "brief", "seed"], key_rows)
    scores = _write(
        tmp_path / "scores.csv",
        ["listen_file", "brief_fit", "words_clear", "artefacts", "notes"],
        rows,
    )
    ba.lock(scores, listen)
    out = "\n".join(ba.analyse(scores, key, None, {"a": "cot-off"}))
    assert "name the comparison with --pair c:NEW" in out and "--pair f:NEW" in out, out
    pairs = [
        ba.parse_pair("c:batched=a:default"),
        ba.parse_pair("f:B-auto=f:A-controlled"),
        ba.parse_pair("f:C-reference=f:A-controlled"),
    ]
    out = "\n".join(ba.analyse(scores, key, None, {"a": "cot-off"}, pairs))
    assert (
        "c:batched vs a:default: 3 pairs, 3 won" in out and "CHANGE the default to c:batched" in out
    )
    assert "CHANGE the default to f:B-auto" in out, out
    assert "KEEP the default (f:A-controlled)" in out, out
    with pytest.raises(ba.AnalysisError, match="no arm nope in test f"):
        ba.analyse(scores, key, None, {}, [ba.parse_pair("f:nope=f:A-controlled")])
    with pytest.raises(ba.AnalysisError, match="TEST:NEW_ARM=TEST:DEFAULT_ARM"):
        ba.parse_pair("f-B-auto")


def test_bad_scores_are_refused(tmp_path: Path) -> None:
    bad = _write(
        tmp_path / "scores.csv",
        ["listen_file", "brief_fit", "words_clear", "artefacts"],
        [["x.flac", 6, 3, 3]],
    )
    with pytest.raises(ba.AnalysisError, match="1-5"):
        ba.read_scores(bad)
    missing = _write(tmp_path / "s2.csv", ["listen_file", "brief_fit"], [["x.flac", 3]])
    with pytest.raises(ba.AnalysisError, match="missing columns"):
        ba.read_scores(missing)


def test_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    scores, key = _bench(tmp_path, [5, 5, 5], [3, 3, 3])
    assert ba.main(["analyse", str(scores), str(key)]) == 2
    assert "no scores.lock" in capsys.readouterr().err
    assert ba.main(["lock", str(scores), "--listen", str(tmp_path / "listen")]) == 0
    assert ba.main(["analyse", str(scores), str(key), "--new", "a=new"]) == 0
    assert "CHANGE the default to new" in capsys.readouterr().out
