"""Benches survive a dropped SSH connection and never run twice (S2 2026-12-17, D-173): the owner's
first bench died with the window, a second survived it, and two benches ran at once for a while."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from omu.services import bench_runner as br


def test_a_second_bench_is_refused_while_the_first_runs(tmp_path: Path) -> None:
    lock = tmp_path / "bench.lock"
    br.acquire(
        lock, pid=111, command="gpu.py bench a.json", log=tmp_path / "a.log", alive=lambda _: True
    )
    with pytest.raises(br.BenchBusy) as err:
        br.acquire(
            lock,
            pid=222,
            command="voice.py bench v.json",
            log=tmp_path / "v.log",
            alive=lambda _: True,
        )
    msg = str(err.value)
    assert "A bench is already running (pid 111" in msg and "gpu.py bench a.json" in msg
    assert "--status" in msg
    assert json.loads(lock.read_text())["pid"] == 111


def test_a_lock_left_by_a_dead_bench_is_replaced_with_a_note(tmp_path: Path) -> None:
    lock = tmp_path / "bench.lock"
    br.acquire(lock, pid=111, command="old", log=tmp_path / "a.log", alive=lambda _: True)
    note = br.acquire(lock, pid=222, command="new", log=tmp_path / "b.log", alive=lambda _: False)
    assert note == "A lock left by pid 111 (no longer running) was removed."
    assert json.loads(lock.read_text())["pid"] == 222


def test_release_removes_only_its_own_lock(tmp_path: Path) -> None:
    lock = tmp_path / "bench.lock"
    br.acquire(lock, pid=111, command="x", log=tmp_path / "a.log", alive=lambda _: True)
    br.release(lock, pid=222)
    assert lock.exists()
    br.release(lock, pid=111)
    assert not lock.exists()


def test_status_reports_progress_and_the_last_lines(tmp_path: Path) -> None:
    lock, log = tmp_path / "bench.lock", tmp_path / "bench.log"
    log.write_text(
        "52 GPU jobs\n[1/52] test 0, arm default\n[2/52] test a, arm default\nkey="
        + "s" * 3
        + "\n",
        encoding="utf-8",
    )
    br.acquire(lock, pid=111, command="gpu.py bench a.json", log=log, alive=lambda _: True)
    text = "\n".join(br.status(lock, alive=lambda _: True))
    assert "Running: pid 111" in text and "job 2 of 52" in text
    assert "[2/52] test a, arm default" in text and str(log) in text
    assert "\n".join(br.status(lock, alive=lambda _: False)).startswith(
        "Not running: the last bench (pid 111) ended"
    )
    br.release(lock, pid=111)
    assert br.status(lock, alive=lambda _: True) == ["No bench is running."]


@pytest.mark.skipif(sys.platform == "win32", reason="sessions and hangups are POSIX")
def test_a_detached_bench_survives_its_terminal_going_away(tmp_path: Path) -> None:
    """The child starts its own session, so the SSH hangup (SIGHUP to the terminal's process
    group) never reaches it; its output goes to the log, its input is /dev/null."""
    log = tmp_path / "run" / "bench.log"
    marker = tmp_path / "done"
    code = (
        "import os, signal, sys, time; time.sleep(0.5); "
        f"open({str(marker)!r}, 'w').write(str(os.getsid(0))); print('finished', flush=True)"
    )
    pid = br.detach([sys.executable, "-c", code], log)
    assert os.getpgid(pid) != os.getpgid(0)
    for _ in range(50):
        if marker.exists():
            break
        time.sleep(0.1)
    assert marker.read_text() == str(pid)  # it leads its own session
    time.sleep(0.2)
    assert "finished" in log.read_text()


def test_alive_on_this_machine() -> None:
    assert br.alive(os.getpid())
    assert not br.alive(2**22 + 12345)


def test_background_restarts_itself_in_the_foreground_with_the_run_folder(tmp_path: Path) -> None:
    seen: list[tuple[list[str], Path]] = []

    def spawn(cmd: list[str], log: Path) -> int:
        seen.append((cmd, log))
        return 4242

    out = tmp_path / "run"
    lines = br.background(
        tmp_path / "bench.lock",
        "gpu.py",
        ["bench", "p.json", "--yes", "--out", "x"],
        out,
        spawn=spawn,
    )
    cmd, log = seen[0]
    assert cmd[1:] == ["gpu.py", "bench", "p.json", "--yes", "--foreground", "--out", str(out)]
    assert log == out / "bench.log"
    assert "Started in the background: pid 4242" in lines[0] and "kill 4242" in lines[-1]


def test_background_refuses_while_a_bench_runs(tmp_path: Path) -> None:
    lock = tmp_path / "bench.lock"
    br.acquire(
        lock, pid=111, command="voice.py bench v.json", log=tmp_path / "v.log", alive=lambda _: True
    )
    with pytest.raises(br.BenchBusy, match=r"voice\.py bench v\.json"):
        br.background(
            lock,
            "gpu.py",
            ["bench"],
            tmp_path / "run",
            alive=lambda _: True,
            spawn=lambda c, log: pytest.fail("must not start"),
        )
