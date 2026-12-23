"""Benches run detached from the SSH window, one at a time (S2 2026-12-17, D-173).

S2: the owner's bench died with a dropped SSH connection; restarted with nohup, the first one had
survived after all, and two ran at once until the owner killed one. Here a bench started with --yes
runs in its own session (an SSH hangup never reaches it), writes to a log in its run folder, and
holds one lock shared by `gpu.py bench` and `voice.py bench` (one GPU, one bench)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

PROGRESS = re.compile(r"^\[(\d+)/(\d+)\]")


class BenchBusy(Exception):
    pass


def _busy(info: dict[str, object], other: int) -> BenchBusy:
    return BenchBusy(
        f"A bench is already running (pid {other}, started {info.get('started')}: "
        f"{info.get('command')}). Nothing was started. Follow it: gpu.py bench --status"
    )


def alive(pid: int) -> bool:
    """Is a process with this id running on this machine?"""
    if pid <= 0:
        return False
    if sys.platform == "win32":  # os.kill(pid, 0) would send CTRL_C_EVENT on Windows
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        try:
            ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        finally:
            kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read(lock: Path) -> dict[str, object] | None:
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pid(info: dict[str, object]) -> int:
    value = info.get("pid")
    return value if isinstance(value, int) else -1


def acquire(
    lock: Path,
    *,
    pid: int,
    command: str,
    log: Path,
    alive: Callable[[int], bool] = alive,
) -> str | None:
    """Take the lock for `pid`, or raise BenchBusy. A lock whose process is gone is replaced; the
    note saying so is returned. Created with O_EXCL, so two benches starting at once can't both
    get it."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    note = None
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            info = _read(lock) or {}
            other = _pid(info)
            if alive(other):
                raise _busy(info, other) from None
            with contextlib.suppress(FileNotFoundError):
                lock.unlink()
            note = f"A lock left by pid {other} (no longer running) was removed."
            continue
        started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "started": started, "command": command, "log": str(log)}, f)
        return note
    raise BenchBusy("Could not take the bench lock; try again.")


def release(lock: Path, *, pid: int) -> None:
    info = _read(lock)
    if info is not None and _pid(info) == pid:
        with contextlib.suppress(FileNotFoundError):
            lock.unlink()


def _tail(log: Path, n: int = 5) -> list[str]:
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ["(no log yet)"]
    return lines[-n:]


def status(lock: Path, *, alive: Callable[[int], bool] = alive) -> list[str]:
    info = _read(lock)
    if info is None:
        return ["No bench is running."]
    pid, log = _pid(info), Path(str(info.get("log")))
    lines = _tail(log)
    try:
        every = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        every = []
    done = [m for line in every if (m := PROGRESS.match(line))]
    progress = f"; job {done[-1].group(1)} of {done[-1].group(2)}" if done else ""
    if alive(pid):
        head = f"Running: pid {pid} since {info.get('started')}{progress}: {info.get('command')}"
    else:
        head = (
            f"Not running: the last bench (pid {pid}) ended or was stopped{progress}. "
            "The next bench clears its lock."
        )
    return [head, f"Log: {log}", *(f"  {x}" for x in lines)]


def detach(cmd: list[str], log: Path) -> int:
    """Start `cmd` in its own session, output to `log`, no terminal: a closed SSH window or a
    hangup doesn't stop it. Returns its pid."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        windows = sys.platform == "win32"
        proc = subprocess.Popen(  # noqa: S603 - our own script and arguments
            cmd,
            # Python buffers a file 8 KB at a time: S3's bench.log showed lines long after they
            # happened (D-203). Unbuffered, every line is in the log at once.
            env=os.environ | {"PYTHONUNBUFFERED": "1"},
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            close_fds=True,
            creationflags=0x00000008 | 0x00000200 if windows else 0,  # DETACHED, NEW_GROUP
            start_new_session=not windows,
        )
    return proc.pid


def background(
    lock: Path,
    script: str,
    argv: list[str],
    out: Path,
    *,
    alive: Callable[[int], bool] = alive,
    spawn: Callable[[list[str], Path], int] = detach,
) -> list[str]:
    """Start this bench again with --foreground, detached, writing to <out>/bench.log. Refused at
    once while another bench holds the lock (the child takes the lock itself)."""
    info = _read(lock)
    if info is not None and alive(_pid(info)):
        raise _busy(info, _pid(info))
    args, skip = [], False
    for a in argv:  # the run folder is fixed here, so the log and the results share it
        if skip:
            skip = False
        elif a == "--out":
            skip = True
        elif not a.startswith("--out="):
            args.append(a)
    log = out / "bench.log"
    pid = spawn([sys.executable, script, *args, "--foreground", "--out", str(out)], log)
    return [
        f"Started in the background: pid {pid}. A dropped SSH window doesn't stop it.",
        f"Log: {log}",
        "Follow it: gpu.py bench --status   (or: tail -f the log; Ctrl+C there stops only tail)",
        f"Stop it: kill {pid}",
    ]
