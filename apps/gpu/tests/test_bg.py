# ruff: noqa: S603, S607  (the tests run the real bg.sh with the system bash on purpose)
"""bg.sh (D-073): pod scripts survive a dropped web terminal, with logs, a running check and a
refused second copy. Runs the real script with bash; the hangup test needs setsid (Linux)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

BG = Path(__file__).resolve().parents[1] / "bg.sh"
pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs a POSIX bash"
)


def bg(logs: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"OMU_GPU_LOGS": str(logs)}
    return subprocess.run(
        ["bash", str(BG), *args], capture_output=True, text=True, env=env, timeout=30, check=False
    )


def wait_for(path: Path, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists() and path.read_text().strip():
            return
        time.sleep(0.05)
    raise AssertionError(f"{path} never appeared")


def script(tmp_path: Path, body: str) -> Path:
    s = tmp_path / "job.sh"
    s.write_text(body)
    return s


def test_runs_in_the_background_with_log_and_exit_code(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    job = script(tmp_path, 'echo "step 1 of $1"; sleep 1; echo done; exit 3\n')
    out = bg(logs, "run", "setup", str(job), "7")
    assert out.returncode == 0 and "started setup in the background" in out.stdout
    assert "running (pid" in bg(logs, "status", "setup").stdout
    again = bg(logs, "run", "setup", str(job))
    assert again.returncode == 1 and "already running" in again.stderr
    wait_for(logs / "setup.exit")
    status = bg(logs, "status", "setup").stdout
    assert "finished, exit code 3" in status and "done" in status
    assert (logs / "setup.log").read_text() == "step 1 of 7\ndone\n"


def test_a_rerun_after_it_finished_keeps_the_old_log(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    job = script(tmp_path, "echo run\n")
    bg(logs, "run", "start", str(job))
    wait_for(logs / "start.exit")
    bg(logs, "run", "start", str(job))
    wait_for(logs / "start.exit")
    assert (logs / "start.log.1").read_text() == "run\n"
    assert bg(logs, "status", "start").stdout.startswith("start: finished, exit code 0")


def test_status_of_something_never_started_and_bad_input(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    assert bg(logs, "status", "setup").stdout == "setup: never started\n"
    assert bg(logs, "run", "Bad Name", str(BG)).returncode == 1
    assert bg(logs, "run", "setup", str(tmp_path / "missing.sh")).returncode == 1
    assert bg(logs, "frobnicate").returncode == 1


def test_environment_is_passed_through(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    job = script(tmp_path, 'echo "idle=$OMU_GPU_IDLE_STOP_MINUTES"\n')
    env = os.environ | {"OMU_GPU_LOGS": str(logs), "OMU_GPU_IDLE_STOP_MINUTES": "3"}
    subprocess.run(["bash", str(BG), "run", "start", str(job)], env=env, check=True, timeout=30)
    wait_for(logs / "start.exit")
    assert (logs / "start.log").read_text() == "idle=3\n"


@pytest.mark.skipif(shutil.which("setsid") is None, reason="needs setsid")
def test_survives_the_terminal_hanging_up(tmp_path: Path) -> None:
    """A web terminal closing sends SIGHUP to its whole session; the job is in another one."""
    logs = tmp_path / "logs"
    job = script(tmp_path, "sleep 2; echo survived\n")
    env = os.environ | {"OMU_GPU_LOGS": str(logs)}
    terminal = subprocess.Popen(  # stands in for the web terminal's shell
        ["bash", "-c", f'bash "{BG}" run setup "{job}"; sleep 30'],
        env=env,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
    )
    wait_for(logs / "setup.pid")
    os.killpg(terminal.pid, signal.SIGHUP)
    terminal.wait(timeout=10)
    wait_for(logs / "setup.exit")
    assert (logs / "setup.exit").read_text().strip() == "0"
    assert (logs / "setup.log").read_text() == "survived\n"
