"""What GPU session S3 (2026-12-19) found, and its fixes on the server's side (D-203): voice mode
for `session start --voice`, the install's reasons and log, the size check before any GPU time,
and a bench log written as it happens. Fakes only: no pod, no RunPod, no database."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from omu.providers.gpu import JobResult
from omu.services import bench_runner as br
from omu.services import gpu_session, session_state
from omu.services import voice_bench as vb
from tests.unit.test_gpu_session import ENV_BETWEEN, GO, KEY, World, env_lines
from tests.unit.test_voice_bench import FakeGpu, fake_dataset, plan


@pytest.fixture
def w(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.env.write_text(ENV_BETWEEN)
    world.env.chmod(0o600)
    return world


# --- D: voice mode ------------------------------------------------------------------------------


async def test_a_voice_session_starts_no_acestep_and_switches_only_the_voice(w: World) -> None:
    w.answers = list(GO)
    w.checks.smoke_ok = w.checks.transcribe_ok = False  # they must not run at all
    assert await gpu_session.start(w.cfg(voice=True), w.deps()) == 0
    assert w.runpod.created[0].env["OMU_GPU_MODE"] == "voice"
    env = env_lines(w)
    assert env["VOICE_PROVIDER"] == "gpu"
    assert "MUSIC_PROVIDER" not in env or env["MUSIC_PROVIDER"] != "ace_step"
    assert "STT_PROVIDER" not in env or env["STT_PROVIDER"] != "faster_whisper"
    state = session_state.load(w.state_path)
    assert state is not None and state.mode == "voice" and state.step == "ready"
    text = w.text()
    assert "smoke test and the transcription check are skipped" in text
    assert "Ready for voice work" in text and "no songs" in text
    assert KEY not in text
    assert await gpu_session.end(w.cfg(), w.deps()) == 0
    assert env_lines(w).get("VOICE_PROVIDER", "off") == "off"


async def test_a_normal_session_has_no_mode_line_and_runs_both_checks(w: World) -> None:
    w.answers = list(GO)
    assert await gpu_session.start(w.cfg(), w.deps()) == 0
    assert "OMU_GPU_MODE" not in w.runpod.created[0].env
    assert "Smoke test passed" in w.text() and "Transcription check passed" in w.text()


async def test_the_transcription_check_can_be_skipped_and_the_smoke_still_runs(w: World) -> None:
    w.answers = list(GO)
    w.checks.transcribe_ok = False  # it must not run
    assert await gpu_session.start(w.cfg(transcribe_check=False), w.deps()) == 0
    assert "Smoke test passed" in w.text() and "Whisper stays unloaded" in w.text()
    assert env_lines(w)["MUSIC_PROVIDER"] == "ace_step"  # a normal session otherwise


def test_an_old_progress_file_without_a_mode_is_a_full_session(tmp_path: Path) -> None:
    data = {"session_id": "s", "step": "ready", "pod_name": "p", "gpu_type_id": "g",
            "gpu_name": "g", "cloud": "SECURE", "price_per_hr": 0.9, "limit_usd": 2.0,
            "created_at": "2026-12-19T00:00:00+00:00"}  # fmt: skip
    path = tmp_path / "gpu-session.json"
    path.write_text(json.dumps(data))
    state = session_state.load(path)
    assert state is not None and state.mode == "full"


# --- B, F: the install's reasons and log --------------------------------------------------------


class SetupGpu(FakeGpu):
    """The pod's setup_voice job as D-203 returns it: status, reasons and the install log."""

    async def run(self, kind: str, params: dict[str, Any], inputs: dict[str, bytes], key: str,
                  timeout_s: float | None = None) -> JobResult:  # fmt: skip
        r = await super().run(kind, params, inputs, key, timeout_s)
        if kind == "setup_voice":
            r.outputs["setup-errors.json"] = json.dumps(
                {"seedvc": 'exit 2: error: Expected `--hash`, found `"--pre"` in /workspace/x/y'}
            ).encode()
            r.outputs["setup.log"] = b"== separator\nok\n== seedvc\nerror: ...\n"
        return r


async def test_the_bench_shows_why_a_tool_failed_and_keeps_the_install_log(tmp_path: Path) -> None:
    gpu = SetupGpu()
    gpu.broken = {"seedvc": "failed"}
    said: list[str] = []
    out = tmp_path / "out"
    await vb.run(plan(tmp_path), gpu, out, dataset=fake_dataset, say=said.append)  # type: ignore[arg-type]
    text = "\n".join(said)
    assert "seedvc failed: exit 2: error: Expected `--hash`" in text
    assert "/workspace/x/y" not in text  # pod paths are left out, as for every tool message
    assert (out / "key" / "setup.log").read_bytes().startswith(b"== separator")
    assert sorted(p.name for p in out.iterdir()) == ["key", "listen"]  # nothing beside listen/


async def test_an_older_pod_without_reasons_or_log_still_works(tmp_path: Path) -> None:
    from omu.providers.voice import GpuVoiceConverter

    result = await GpuVoiceConverter(FakeGpu()).install(["separator"])  # type: ignore[arg-type]
    assert result.status == {"separator": "ok"} and result.reasons == {} and result.log == b""


# --- E: sizes, before any GPU time --------------------------------------------------------------


def test_a_song_over_the_pods_limit_is_refused_with_what_to_do(tmp_path: Path) -> None:
    p = plan(tmp_path)
    assert vb.size_problems(p) == []
    big = Path(p.songs["arabic"])
    with big.open("r+b") as f:  # 67 MB like S3's 24-bit arabic.flac, without writing 67 MB
        f.truncate(67_000_000)
    problems = vb.size_problems(p)
    assert len(problems) == 1
    assert "song arabic" in problems[0] and "67.0 MB" in problems[0]
    assert str(vb.MAX_AUDIO_BYTES) in problems[0] and "16-bit FLAC" in problems[0]
    assert vb.size_problems(plan(tmp_path), dataset_bytes=vb.MAX_ZIP_BYTES + 1)[0].startswith(
        "the training zip"
    )


def test_the_limits_are_the_pods_own() -> None:
    config = Path(__file__).parents[3] / "gpu" / "src" / "omu_gpu" / "config.py"
    text = config.read_text(encoding="utf-8")
    assert "max_blob_bytes: int = 60 * 1024 * 1024" in text
    assert "max_model_bytes: int = 1536 * 1024 * 1024" in text
    assert vb.MAX_AUDIO_BYTES == 60 * 1024 * 1024 and vb.MAX_ZIP_BYTES == 1536 * 1024 * 1024


# --- G: the bench log as it happens ---------------------------------------------------------


def test_a_detached_bench_writes_each_line_at_once(tmp_path: Path) -> None:
    """Without -u or PYTHONUNBUFFERED, Python holds a file's output in 8 KB blocks: S3's log
    showed lines long after they happened. The line must be in the log while the child still
    runs."""
    log = tmp_path / "bench.log"
    done = tmp_path / "done"
    code = (
        f"import os, time; print('first line'); time.sleep(3); open({str(done)!r}, 'w').write('x')"
    )
    br.detach([sys.executable, "-c", code], log)
    for _ in range(25):
        if "first line" in log.read_text(errors="replace"):
            break
        time.sleep(0.1)
    assert "first line" in log.read_text(errors="replace")
    assert not done.exists()  # it was still running: the line came as it happened
    for _ in range(60):
        if done.exists():
            break
        time.sleep(0.1)
