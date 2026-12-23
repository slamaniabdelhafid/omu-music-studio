"""fetch_models.py (D-166): ACE-Step's models from Hugging Face at a pinned revision into its own
checkpoints folder, each try in a child that is stopped when the folder stops growing, three tries,
before ACE-Step starts."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

SPEC = importlib.util.spec_from_file_location(
    "omu_fetch_models", Path(__file__).resolve().parents[1] / "fetch_models.py"
)
assert SPEC and SPEC.loader
fetch: ModuleType = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch)


class Proc:
    """A child try: finishes with `code` after `polls` checks, or never (polls=None)."""

    def __init__(self, code: int = 0, polls: int | None = 2) -> None:
        self.code, self.polls, self.returncode, self.killed = code, polls, None, False

    def poll(self) -> int | None:
        if self.polls is not None:
            if self.polls == 0:
                self.returncode = self.code
            self.polls -= 1
        return self.returncode

    def kill(self) -> None:
        self.killed = True

    def wait(self) -> int:
        self.returncode = -9
        return -9


class World:
    def __init__(self, procs: list[Proc], growth: int = 0) -> None:
        self.procs, self.started, self.t, self.bytes, self.growth = procs, [], 0.0, 0, growth
        self.waits: list[float] = []

    def start(self, dest: str) -> Proc:
        self.started.append(dest)
        return self.procs[len(self.started) - 1]

    def measure(self, dest: str) -> int:
        self.bytes += self.growth
        return self.bytes

    def sleep(self, s: float) -> None:
        self.t += s
        self.waits.append(s)

    def run(self, **kw: Any) -> int:
        return int(
            fetch.main(
                "ckpt",
                start=self.start,
                measure=self.measure,
                clock=lambda: self.t,
                sleep=self.sleep,
                **kw,
            )
        )


def test_the_pinned_repo_and_revision() -> None:
    assert fetch.REPO == "ACE-Step/Ace-Step1.5" and len(fetch.REVISION) == 40


def test_a_try_that_finishes_is_the_end(capsys: Any) -> None:
    w = World([Proc(0)], growth=10)
    assert w.run() == 0 and w.started == ["ckpt"]
    assert "model download: complete" in capsys.readouterr().out


def test_a_try_that_hangs_is_stopped_and_the_next_one_runs(capsys: Any) -> None:
    """A call that never returns (seen with huggingface_hub 0.36.0 + hf-xet 1.2.0 on 2026-12-12,
    through a throttling proxy) must not hold the session: no growth for 60 s stops it."""
    hung = Proc(polls=None)
    w = World([hung, Proc(0)])
    assert w.run() == 0
    out = capsys.readouterr().out
    assert hung.killed and len(w.started) == 2
    assert "try 1 failed (no progress for 60 s)" in out and "complete" in out


def test_a_growing_folder_is_never_stopped() -> None:
    slow = Proc(0, polls=100)  # 500 s of steady growth
    w = World([slow], growth=1)
    assert w.run() == 0 and not slow.killed


def test_three_failures_are_a_failure(capsys: Any) -> None:
    w = World([Proc(1), Proc(1), Proc(1)])
    assert w.run() == 1
    out = capsys.readouterr().out
    assert "try 3 failed (exit 1)" in out and "failed 3 times" in out
    assert [s for s in w.waits if s in (10,)] == [
        10
    ]  # pauses of 5 s then 10 s, none after the last
    assert w.t <= 3 * 60 + 15 + 3 * 5  # worst case: about 4 minutes, then start.sh fails


def test_a_try_that_trickles_is_stopped_by_the_overall_limit(capsys: Any) -> None:
    """Some growth every minute keeps a try alive; 25 minutes in all is the most it may take."""
    trickle = Proc(0, polls=None)
    w = World([trickle], growth=1)
    assert w.run() == 1
    out = capsys.readouterr().out
    assert trickle.killed and len(w.started) == 1
    assert "took longer than 25 min" in out
    assert w.t <= fetch.MAX_TOTAL_S + fetch.POLL_S


def test_the_child_downloads_over_plain_https_not_hf_xet(monkeypatch: Any) -> None:
    """hf-xet 1.2.0 holds a file in memory and writes it at the end (seen 2026-12-12: 55 s of
    no growth anywhere, then 337 MB at once), so nothing can tell a live download from a dead one;
    plain HTTPS writes 10 MiB blocks and resumes a partial file."""
    seen: dict[str, Any] = {}

    def popen(cmd: list[str], env: dict[str, str]) -> str:
        seen.update(cmd=cmd, env=env)
        return "proc"

    monkeypatch.setattr(fetch.subprocess, "Popen", popen)
    monkeypatch.setenv("HF_HUB_ENABLE_HF_TRANSFER", "1")  # as on RunPod
    assert fetch.child("ckpt") == "proc"
    assert seen["env"]["HF_HUB_DISABLE_XET"] == "1"
    # RunPod's images set HF_HUB_ENABLE_HF_TRANSFER=1 (runpod/containers base Dockerfile), and
    # ACE-Step's environment has no hf_transfer: every plain download then raised ValueError at the
    # first file (S1 retry, 2026-12-12; reproduced on the owner's PC the same day).
    assert seen["env"]["HF_HUB_ENABLE_HF_TRANSFER"] == "0"
    assert seen["cmd"][-2:] == ["--once", "ckpt"]


def test_three_hung_tries_give_up_in_about_4_minutes(capsys: Any) -> None:
    """The owner's limit (2026-12-12): a failed download must end the session within about
    5 minutes. start.sh fails when this returns; the server sees it at its next 10 s poll."""
    hung = [Proc(polls=None), Proc(polls=None), Proc(polls=None)]
    w = World(hung)
    assert w.run() == 1
    assert all(p.killed for p in hung)
    assert w.t <= 3 * (fetch.STALL_S + fetch.POLL_S) + 5 + 10  # 210 s at most
    assert "failed 3 times" in capsys.readouterr().out


def test_the_child_ignores_settings_that_would_stop_or_redirect_the_download(
    monkeypatch: Any,
) -> None:
    """Defaults no pod setting can change: online, Hugging Face itself, no hf_transfer, no xet.
    Proxies are kept (a pod that needs one would need it here too)."""
    seen: dict[str, Any] = {}
    monkeypatch.setattr(fetch.subprocess, "Popen", lambda cmd, env: seen.update(env=env))
    for k, v in {
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_ENDPOINT": "https://mirror.example",
        "HTTPS_PROXY": "http://proxy.example:3128",
    }.items():
        monkeypatch.setenv(k, v)
    fetch.child("ckpt")
    env = seen["env"]
    assert env["HF_HUB_OFFLINE"] == "0" and "TRANSFORMERS_OFFLINE" not in env
    assert env["HF_ENDPOINT"] == "https://huggingface.co"
    assert env["HTTPS_PROXY"] == "http://proxy.example:3128"


def test_the_log_starts_with_the_download_settings_and_never_a_secret(
    monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setenv("HF_HOME", "/workspace/models/hf")
    monkeypatch.setenv("HF_HUB_ENABLE_HF_TRANSFER", "1")
    monkeypatch.setenv("HF_TOKEN", "hf_secret_value_123")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:pw@proxy.example:3128")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    w = World([Proc(0)], growth=10)
    assert w.run() == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("model download: settings: ")
    assert "HF_HOME=/workspace/models/hf" in first
    assert "HF_HUB_ENABLE_HF_TRANSFER=1 (the child uses 0)" in first
    assert "HF_TOKEN set" in first and "HTTPS_PROXY set" in first and "HTTP_PROXY unset" in first
    assert "hf_secret_value_123" not in first and "pw@" not in first
