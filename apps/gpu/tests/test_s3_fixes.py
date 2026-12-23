# ruff: noqa: S603, S607  (the tests run our own Applio runner and setup_voice.sh)
"""What GPU session S3 (2026-12-19) found, and its fixes (D-203): Applio's thread count, the memory
check before a voice job, voice mode (no ACE-Step), and the install's reasons and log. No GPU,
no tool, no network: fakes stand in."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from omu_gpu import voice
from omu_gpu.app import create_app
from omu_gpu.backends import GpuBackend
from omu_gpu.config import Settings
from omu_gpu.jobs import Job

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}
RUNNER = Path(voice.__file__).with_name("applio_run.py")
SETUP = Path(__file__).parents[1] / "setup_voice.sh"
posix_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs a POSIX bash (CI)"
)

# --- C: Applio's cores -------------------------------------------------------------------------


def test_applio_cores_are_a_setting_of_at_most_four() -> None:
    assert voice.train_params({"trainer": "applio"})["cpu_cores"] == 4
    assert voice.train_params({"trainer": "applio", "cpu_cores": 2})["cpu_cores"] == 2
    assert voice.train_params({"trainer": "applio", "cpu_cores": 64})["cpu_cores"] == 4
    assert voice.train_params({"trainer": "applio", "cpu_cores": 0})["cpu_cores"] == 1
    assert "cpu_cores" not in voice.train_params({"trainer": "seedvc"})


def test_applio_never_gets_more_cores_than_the_container_can_use() -> None:
    assert voice.applio_cores(4, usable=2) == 2
    assert voice.applio_cores(4, usable=128) == 4
    assert voice.applio_cores(3, usable=128) == 3
    assert 1 <= voice.applio_cores(4) <= 4  # this machine's own count


def test_usable_cpus_reads_the_cgroup_quota(tmp_path: Path) -> None:
    (tmp_path / "cpu.max").write_text("150000 100000\n")  # 1.5 CPUs: 2 usable
    assert voice.usable_cpus(tmp_path) <= 2
    (tmp_path / "cpu.max").write_text("max 100000\n")  # no quota: affinity and cpu_count only
    assert voice.usable_cpus(tmp_path) >= 1
    v1 = tmp_path / "v1"
    (v1 / "cpu").mkdir(parents=True)
    (v1 / "cpu" / "cpu.cfs_quota_us").write_text("300000")
    (v1 / "cpu" / "cpu.cfs_period_us").write_text("100000")
    assert voice.usable_cpus(v1) <= 3


def test_the_applio_runner_passes_the_capped_cores(tmp_path: Path) -> None:
    """S3's failure: os.cpu_count() (the host's) reached Applio. Now the spec's number does."""
    (tmp_path / "core.py").write_text(
        "import json\n"
        "def _log(name, cores):\n"
        "    open('cores.jsonl', 'a').write(json.dumps([name, cores]) + '\\n')\n"
        "def run_preprocess_script(cpu_cores, **kw): _log('preprocess', cpu_cores)\n"
        "def run_extract_script(cpu_cores, **kw): _log('extract', cpu_cores)\n"
        "def run_train_script(**kw): return 'ok'\n"
    )
    train = voice.train_params({"trainer": "applio", "cpu_cores": 3})
    spec = tmp_path / "train.json"
    spec.write_text(json.dumps({"action": "train", "name": "omu", "dataset": "d", **train}))
    subprocess.run([sys.executable, str(RUNNER), str(spec)], cwd=tmp_path, check=True)
    logged = [json.loads(x) for x in (tmp_path / "cores.jsonl").read_text().splitlines()]
    assert logged == [["preprocess", 3], ["extract", 3]]


# --- D: the memory check and voice mode ---------------------------------------------------------

S3_MEMORY = (8.2, 24.0, [(1995, 11.45), (2554, 4.31)])  # nvidia-smi after S3's failure, in GB


def test_too_little_free_memory_gives_a_clear_message_naming_acestep() -> None:
    names = {1995: "ACE-Step", 2554: "omu-gpu"}
    msg = voice.memory_problem("train_voice", 10.0, S3_MEMORY, names)
    assert msg is not None
    assert "8.2 GB free of 24.0 GB" in msg and "about 10 GB" in msg and "a guess" in msg
    assert "ACE-Step 11.4 GB" in msg and "omu-gpu 4.3 GB" in msg
    assert "--voice" in msg
    assert voice.memory_problem("train_voice", 8.0, S3_MEMORY, names) is None
    assert voice.memory_problem("train_voice", 10.0, None, names) is None  # unknown: go on
    assert voice.memory_problem("train_voice", 0.0, S3_MEMORY, names) is None  # turned off


def test_nvidia_smi_output_is_read() -> None:
    def fake(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        out = (
            "8396, 24564\n"
            if "--query-gpu=memory.free,memory.total" in cmd
            else ("1995, 11722\n2554, 4414\n")
        )
        return subprocess.CompletedProcess(cmd, 0, out, "")

    free, total, users = voice.gpu_memory(fake) or (0, 0, [])
    assert round(free, 1) == 8.2 and round(total, 1) == 24.0
    assert [p for p, _ in users] == [1995, 2554]

    def missing(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("nvidia-smi")

    assert voice.gpu_memory(missing) is None


def _job(kind: str, params: dict[str, Any]) -> Job:
    return Job(id="a" * 32, kind=kind, params=params, inputs={}, idempotency_key="k" * 8)


def test_a_voice_job_is_refused_before_it_starts_when_memory_is_short(tmp_path: Path) -> None:
    pid_file = tmp_path / "acestep.pid"
    pid_file.write_text("1995\n")
    s = Settings(api_key=KEY, tools_dir=tmp_path, acestep_pid_file=pid_file)
    backend = GpuBackend(s, memory=lambda: S3_MEMORY)
    job = _job("train_voice", {"trainer": "applio"})
    with pytest.raises(RuntimeError, match="not enough free GPU memory for train_voice") as e:
        asyncio.run(backend.run(job, {}, tmp_path, asyncio.Event()))
    assert "ACE-Step 11.4 GB" in str(e.value)


def test_voice_mode_refuses_songs_and_says_so_in_the_status(tmp_path: Path) -> None:
    s = Settings(api_key=KEY, work_dir=tmp_path / "w", backend="stub", mode="voice")
    with TestClient(create_app(s, background=False)) as c:
        assert c.get("/v1/status", headers=AUTH).json()["mode"] == "voice"
        r = c.post(
            "/v1/jobs", headers=AUTH, json={"kind": "generate", "idempotency_key": "song-0001"}
        )
        assert r.status_code == 409 and "voice mode" in r.json()["detail"]
        r = c.post(
            "/v1/jobs",
            headers=AUTH,
            json={"kind": "setup_voice", "params": {"tools": ["separator"]},
                  "idempotency_key": "setup-001"},
        )  # fmt: skip
        assert r.status_code == 202


def test_the_mode_and_memory_needs_come_from_the_environment(monkeypatch: Any) -> None:
    monkeypatch.setenv("OMU_GPU_API_KEY", KEY)
    monkeypatch.setenv("OMU_GPU_MODE", "voice")
    monkeypatch.setenv("OMU_GPU_MIN_FREE_GB_TRAIN", "14")
    s = Settings.from_env()
    assert s.mode == "voice"
    assert s.min_free_gb == {**voice.MIN_FREE_GB, "train_voice": 14.0}
    monkeypatch.setenv("OMU_GPU_MODE", "songs")
    from omu_gpu.config import ConfigError

    with pytest.raises(ConfigError, match="OMU_GPU_MODE"):
        Settings.from_env()


# --- A, B, F: the install --------------------------------------------------------------------


def test_the_install_pins_audioread_and_cleans_the_nightly_torch_lines() -> None:
    script = SETUP.read_text(encoding="utf-8")
    assert 'AUDIOREAD_VERSION="3.1.0"' in script and '"audioread==$AUDIOREAD_VERSION"' in script
    assert "https://download.pytorch.org/whl/cu121" in script
    assert script.count('install_cleaned "$D"') == 2  # Seed-VC and YingMusic
    assert "uv pip install --quiet -r requirements.txt)" not in script.split("seedvc)")[1]


# The first lines of Seed-VC's requirements.txt at 51383ef (YingMusic's at 4974a80 start the same).
SEEDVC_HEAD = """torch --pre --index-url https://download.pytorch.org/whl/nightly/cu126
torchvision --pre --index-url https://download.pytorch.org/whl/nightly/cu126
torchaudio --pre --index-url https://download.pytorch.org/whl/nightly/cu126
accelerate
torch==2.4.0
torchvision==0.19.0
torchaudio==2.4.0
scipy==1.13.1
"""


def _fn(name: str) -> str:
    text = SETUP.read_text(encoding="utf-8")
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


@posix_bash
def test_the_cleaned_requirements_keep_the_pins_and_drop_the_nightly_lines(tmp_path: Path) -> None:
    (tmp_path / "req.txt").write_text(SEEDVC_HEAD)
    body = _fn("clean_requirements") + 'clean_requirements "$1" "$2"'
    r = subprocess.run(
        ["bash", "-c", body, "x", str(tmp_path / "req.txt"), str(tmp_path / "out.txt")],
        capture_output=True, text=True,
    )  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "out.txt").read_text().splitlines() == [
        "accelerate", "torch==2.4.0", "torchvision==0.19.0", "torchaudio==2.4.0", "scipy==1.13.1",
    ]  # fmt: skip
    (tmp_path / "req.txt").write_text("torch --pre --index-url https://x/nightly/cu126\nnumpy\n")
    r = subprocess.run(
        ["bash", "-c", body, "x", str(tmp_path / "req.txt"), str(tmp_path / "out.txt")],
        capture_output=True, text=True,
    )  # fmt: skip
    assert r.returncode == 1 and "no torch== pin" in r.stdout


@posix_bash
def test_a_failed_install_says_why_and_its_log_stays_on_the_pod(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "uv").chmod(0o755)
    env = {**os.environ, "OMU_TOOLS_DIR": str(tmp_path / "tools"),
           "STATUS_FILE": str(tmp_path / "setup.json"),
           "REASONS_FILE": str(tmp_path / "errors.json"),
           "LOG_FILE": str(tmp_path / "setup.log"),
           "OMU_GPU_LOGS": str(tmp_path / "logs"),
           "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}  # fmt: skip
    r = subprocess.run(["bash", str(SETUP), "nosuchtool"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((tmp_path / "setup.json").read_text()) == {"nosuchtool": "failed"}
    why = json.loads((tmp_path / "errors.json").read_text())["nosuchtool"]
    assert why.startswith("exit 1: unknown tool: nosuchtool")
    assert "unknown tool" in (tmp_path / "logs" / "setup_voice-nosuchtool.log").read_text()
    assert (tmp_path / "logs" / "setup_voice.log").read_text() == (
        tmp_path / "setup.log"
    ).read_text()
