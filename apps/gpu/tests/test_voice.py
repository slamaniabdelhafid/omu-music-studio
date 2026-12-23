# ruff: noqa: S603, S607  (the tests run our own scripts, the Applio runner and setup_voice.sh)
"""Voice jobs (D-161): separate_vocals, convert_voice, train_voice. No GPU and no tool is run
here: the commands are checked against the pinned tools' own argument lists, and the stub
backend stands in for the work."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from omu_gpu import voice
from omu_gpu.backends import StubBackend
from omu_gpu.blobs import BlobError, BlobStore
from omu_gpu.jobs import Job, JobManager

RUNNER = Path(voice.__file__).with_name("applio_run.py")


def wav(path: Path, seconds: float = 1.0, rate: int = 44_100) -> Path:
    t = np.arange(int(seconds * rate)) / rate
    sf.write(str(path), 0.2 * np.sin(2 * np.pi * 220 * t), rate)
    return path


def zip_bytes(files: dict[str, bytes]) -> bytes:
    """The same files give the same bytes (and sha256) at any time: a fixed date in each entry.
    (writestr with a bare name stamps the current time, 2 s resolution: two uploads of "the same"
    model straddling a 2 s boundary got different ids; the flaky retry test, 2026-12-10.)"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)), data)
    return buf.getvalue()


def test_the_fake_voice_model_is_the_same_bytes_at_any_time(monkeypatch: Any) -> None:

    files = {"model.pth": b"w", "model.index": b"i"}
    first = zip_bytes(files)
    monkeypatch.setattr(time, "time", lambda: 4_000_000_000.0)  # far from now: another stamp
    assert zip_bytes(files) == first


# --- parameters ----------------------------------------------------------------------------------


def test_convert_params_are_checked_and_limited() -> None:
    p = voice.convert_params({"converter": "seedvc", "pitch": 30, "steps": 500})
    assert p["pitch"] == 12 and p["steps"] == 100
    assert voice.convert_params({"converter": "applio"})["index_rate"] == 0.5
    with pytest.raises(ValueError, match="converter"):
        voice.convert_params({"converter": "someone-elses-voice"})
    with pytest.raises(ValueError, match="pitch"):
        voice.convert_params({"converter": "applio", "pitch": "high"})


def test_train_params_have_a_time_cap() -> None:
    p = voice.train_params({"trainer": "applio", "epochs": 5000, "max_minutes": 999})
    assert p["epochs"] == 1000 and p["max_minutes"] == voice.MAX_TRAIN_MINUTES
    assert voice.train_params({"trainer": "seedvc"})["max_steps"] > 0
    with pytest.raises(ValueError, match="trainer"):
        voice.train_params({"trainer": "yingmusic"})  # zero-shot only: no training code


def test_inputs_each_job_needs() -> None:
    voice.check_inputs("convert_voice", {"converter": "applio"}, {"vocal", "model"})
    voice.check_inputs("convert_voice", {"converter": "seedvc"}, {"vocal", "target"})
    voice.check_inputs("convert_voice", {"converter": "seedvc"}, {"vocal", "target", "model"})
    with pytest.raises(ValueError, match="model"):
        voice.check_inputs("convert_voice", {"converter": "applio"}, {"vocal"})
    with pytest.raises(ValueError, match="target"):
        voice.check_inputs("convert_voice", {"converter": "yingmusic"}, {"vocal"})
    with pytest.raises(ValueError, match="dataset"):
        voice.check_inputs("train_voice", {"trainer": "applio"}, set())


# --- commands, against the pinned tools' own arguments ------------------------------------------


def test_separator_command_uses_kims_melband_roformer(tmp_path: Path) -> None:
    cmd = voice.separator_cmd(
        Path("/v/bin/audio-separator"), tmp_path / "in.wav", tmp_path / "out", Path("/models")
    )
    assert cmd[0].endswith("audio-separator")
    assert (
        cmd[cmd.index("--model_filename") + 1]
        == voice.ROFORMER_MODEL
        == "vocals_mel_band_roformer.ckpt"
    )
    assert cmd[cmd.index("--output_format") + 1] == "FLAC"
    assert cmd[cmd.index("--model_file_dir") + 1] == str(Path("/models"))
    names = json.loads(cmd[cmd.index("--custom_output_names") + 1])
    assert names["Vocals"] == "vocals"


def test_seedvc_commands_match_its_cli(tmp_path: Path) -> None:
    p = voice.convert_params({"converter": "seedvc", "pitch": -2})
    cmd = voice.seedvc_convert_cmd(Path("/py"), tmp_path / "v.wav", tmp_path / "t.wav", tmp_path, p)
    assert cmd[1] == "inference.py"  # Seed-VC's own CLI: GPL code is run, never imported
    for flag in (
        "--source",
        "--target",
        "--output",
        "--diffusion-steps",
        "--f0-condition",
        "--semi-tone-shift",
        "--inference-cfg-rate",
        "--fp16",
    ):
        assert flag in cmd
    assert cmd[cmd.index("--f0-condition") + 1] == "True"
    assert cmd[cmd.index("--semi-tone-shift") + 1] == "-2"
    assert "--checkpoint" not in cmd  # zero-shot
    tuned = voice.seedvc_convert_cmd(
        Path("/py"),
        tmp_path / "v.wav",
        tmp_path / "t.wav",
        tmp_path,
        p,
        checkpoint=tmp_path / "ft.pth",
    )
    assert tuned[tuned.index("--config") + 1] == voice.SEEDVC_CONFIG
    t = voice.seedvc_train_cmd(
        Path("/py"), tmp_path / "data", "omu", voice.train_params({"trainer": "seedvc"})
    )
    assert t[1] == "train.py" and t[t.index("--config") + 1] == voice.SEEDVC_CONFIG
    for flag in ("--dataset-dir", "--run-name", "--batch-size", "--max-steps", "--save-every"):
        assert flag in t


def test_yingmusic_command_matches_its_cli(tmp_path: Path) -> None:
    p = voice.convert_params({"converter": "yingmusic"})
    cmd = voice.yingmusic_cmd(
        Path("/py"), tmp_path / "v.wav", tmp_path / "t.wav", Path("/ck.pth"), "job1", p
    )
    assert cmd[1] == "my_inference.py"
    for flag in (
        "--source",
        "--target",
        "--diffusion-steps",
        "--checkpoint",
        "--expname",
        "--cuda",
        "--fp16",
        "--config",
    ):
        assert flag in cmd
    assert "--accompany" not in cmd  # OMU remixes itself (vocal_fx)


def test_the_applio_runner_calls_core_with_the_pinned_signatures(tmp_path: Path) -> None:
    """A fake core.py with the exact parameter names of Applio 804d930's functions: a keyword the
    real functions don't take would fail here."""
    (tmp_path / "core.py").write_text(
        "import json, os\n"
        "CALLS = []\n"
        "def _log(name, **kw):\n"
        "    with open('calls.jsonl', 'a') as f:\n"
        "        f.write(json.dumps([name, sorted(kw)]) + '\\n')\n"
        "def run_preprocess_script(model_name, dataset_path, sample_rate, cpu_cores,"
        " cut_preprocess, process_effects, chunk_len, overlap_len, normalization_mode='none'):\n"
        "    _log('preprocess', **locals())\n"
        "def run_extract_script(model_name, f0_method, cpu_cores, gpu, sample_rate, embedder_model,"
        " embedder_model_custom=None, include_mutes=2):\n"
        "    _log('extract', **locals())\n"
        "def run_train_script(model_name, save_every_epoch, save_only_latest, save_every_weights,"
        " total_epoch, sample_rate, batch_size, gpu, pretrained, cleanup, index_algorithm='Auto',"
        " cache_data_in_gpu=False, custom_pretrained=False, g_pretrained_path=None,"
        " d_pretrained_path=None, vocoder='HiFi-GAN', checkpointing=False, shutdown_check=False):\n"
        "    _log('train', **locals())\n"
        "    d = os.path.join('logs', model_name); os.makedirs(d, exist_ok=True)\n"
        "    open(os.path.join(d, model_name + '_20e_400s.pth'), 'wb').write(b'w')\n"
        "    open(os.path.join(d, model_name + '.index'), 'wb').write(b'i')\n"
        "def run_index_script(model_name, index_algorithm):\n"
        "    _log('index', **locals())\n"
        "    d = os.path.join('logs', model_name); os.makedirs(d, exist_ok=True)\n"
        "    open(os.path.join(d, model_name + '.index'), 'wb').write(b'i')\n"
        "def run_infer_script(pitch, index_rate, volume_envelope, protect, f0_method, input_path,"
        " output_path, pth_path, index_path, f0_autotune, f0_autotune_strength, proposed_pitch,"
        " proposed_pitch_threshold, export_format, embedder_model, embedder_model_custom=None,"
        " formant_shifting=False, formant_qfrency=1.0, formant_timbre=1.0, sid=0,"
        " inference_engine=None, onnx_precision='auto', cleanup_mode='off', cleanup_strength=12):\n"
        "    _log('infer', **locals()); open(output_path, 'wb').write(b'RIFF')\n"
    )
    train = voice.train_params({"trainer": "applio", "epochs": 20})
    spec = tmp_path / "train.json"
    spec.write_text(json.dumps({"action": "train", "name": "omu", "dataset": "data", **train}))
    subprocess.run([sys.executable, str(RUNNER), str(spec)], cwd=tmp_path, check=True)
    conv = voice.convert_params({"converter": "applio"})
    spec.write_text(
        json.dumps(
            {
                "action": "infer",
                "input": "in.wav",
                "output": "out.wav",
                "pth": "m.pth",
                "index": "m.index",
                **conv,
            }
        )
    )
    subprocess.run([sys.executable, str(RUNNER), str(spec)], cwd=tmp_path, check=True)
    (tmp_path / "logs" / "omu" / "omu.index").unlink()  # as after a training stopped at its cap
    spec.write_text(json.dumps({"action": "index", "name": "omu"}))
    subprocess.run([sys.executable, str(RUNNER), str(spec)], cwd=tmp_path, check=True)
    calls = [json.loads(line)[0] for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert calls == ["preprocess", "extract", "train", "infer", "index"]
    assert (tmp_path / "out.wav").is_file()
    assert voice.applio_weights(tmp_path / "logs" / "omu", "omu") == (
        tmp_path / "logs" / "omu" / "omu_20e_400s.pth",
        tmp_path / "logs" / "omu" / "omu.index",
    )


# --- the voice model zip ------------------------------------------------------------------


def test_safe_unzip_refuses_paths_outside_and_oversized_or_odd_files(tmp_path: Path) -> None:
    good = tmp_path / "good.zip"
    good.write_bytes(zip_bytes({"model.pth": b"w", "model.index": b"i", "voice.json": b"{}"}))
    out = voice.safe_unzip(good, tmp_path / "a", max_bytes=1000)
    assert sorted(p.name for p in out.iterdir()) == ["model.index", "model.pth", "voice.json"]
    for files, msg in (
        ({"../evil.pth": b"x"}, "path"),
        ({"/abs.pth": b"x"}, "path"),
        ({"run.sh": b"x"}, "file type"),
        ({"big.pth": b"x" * 2000}, "too large"),
    ):
        bad = tmp_path / "bad.zip"
        bad.write_bytes(zip_bytes(files))
        with pytest.raises(ValueError, match=msg):
            voice.safe_unzip(bad, tmp_path / "b", max_bytes=1000)


def test_blob_store_takes_a_zip_up_to_the_model_limit(tmp_path: Path) -> None:
    import hashlib

    store = BlobStore(tmp_path, max_bytes=100, max_model_bytes=10_000)
    data = zip_bytes({"model.pth": b"w" * 500})
    sha = hashlib.sha256(data).hexdigest()
    assert store.put_chunk(sha, 0, data, len(data)) == (len(data), True)
    big_audio = b"RIFF" + b"\0\0\0\0" + b"WAVE" + b"\0" * 200
    with pytest.raises(BlobError) as e:
        store.put_chunk(hashlib.sha256(big_audio).hexdigest(), 0, big_audio, len(big_audio))
    assert e.value.status == 413  # audio keeps its own, smaller limit


# --- stub backend and the delete-after-job rule ---------------------------------------------------


def _run(manager: JobManager, kind: str, params: dict, inputs: dict[str, str]) -> Job:
    async def go() -> Job:
        manager.start()
        job, _ = manager.submit(kind, params, inputs, f"k-{kind}")
        while job.status in ("queued", "running"):  # noqa: ASYNC110 (polls like the PC does)
            await asyncio.sleep(0.01)
        await manager.stop()
        return job

    return asyncio.run(go())


def _store(tmp_path: Path) -> tuple[BlobStore, dict[str, str]]:
    import hashlib

    store = BlobStore(tmp_path / "blobs", max_bytes=10**7, max_model_bytes=10**7)
    shas = {}
    for role, data in (
        ("vocal", wav(tmp_path / "v.wav").read_bytes()),
        ("target", wav(tmp_path / "t.wav").read_bytes()),
        ("model", zip_bytes({"model.pth": b"w", "model.index": b"i"})),
        ("dataset", zip_bytes({"sing_fr_01.wav": wav(tmp_path / "d.wav").read_bytes()})),
    ):
        sha = hashlib.sha256(data).hexdigest()
        store.put_chunk(sha, 0, data, len(data))
        shas[role] = sha
    return store, shas


def test_stub_convert_writes_the_vocal_and_a_report_and_the_model_is_deleted(
    tmp_path: Path,
) -> None:
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)
    job = _run(
        manager,
        "convert_voice",
        {"converter": "applio"},
        {"vocal": shas["vocal"], "model": shas["model"]},
    )
    assert job.status == "succeeded", job.error
    assert [o.name for o in job.outputs] == ["converted.flac", "voice.json"]
    report = json.loads((manager.out_dir(job) / "voice.json").read_text())
    assert report["converter"] == "applio" and report["settings"]["index_rate"] == 0.5
    assert not store.path(shas["model"]).exists()  # the voice model never stays on the pod
    assert store.path(shas["vocal"]).exists()


def test_stub_train_returns_a_model_zip_and_the_recordings_are_deleted(tmp_path: Path) -> None:
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)
    job = _run(
        manager, "train_voice", {"trainer": "applio", "epochs": 10}, {"dataset": shas["dataset"]}
    )
    assert job.status == "succeeded", job.error
    assert [o.name for o in job.outputs] == ["voice_model.zip", "train.json"]
    assert not store.path(shas["dataset"]).exists()


def test_a_failed_job_still_deletes_the_model(tmp_path: Path) -> None:
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)
    job = _run(
        manager,
        "convert_voice",
        {"converter": "nobody"},
        {"vocal": shas["vocal"], "model": shas["model"]},
    )
    assert job.status == "failed"
    assert not store.path(shas["model"]).exists()


def test_stub_separate_vocals_gives_two_stems_and_says_which_separator(tmp_path: Path) -> None:
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)
    job = _run(manager, "separate_vocals", {}, {"audio": shas["vocal"]})
    assert job.status == "succeeded", job.error
    assert [o.name for o in job.outputs] == ["vocals.flac", "instrumental.flac", "separation.json"]
    assert (
        json.loads((manager.out_dir(job) / "separation.json").read_text())["separator"]
        == "roformer"
    )


def test_the_setup_script_pins_the_same_commits_the_reports_name() -> None:
    script = (Path(__file__).parents[1] / "setup_voice.sh").read_text(encoding="utf-8")
    from omu_gpu.backends import _voice_report

    for converter in voice.CONVERTERS:
        pin = _voice_report(voice.convert_params({"converter": converter}))["commit"]
        assert f'"{pin}' in script, converter  # the full sha starts with the short one
    assert voice.ROFORMER_MODEL in script
    assert Path(default_yingmusic_checkpoint()).name in script


def default_yingmusic_checkpoint() -> str:
    from omu_gpu.config import Settings

    return Settings(api_key="k" * 32).yingmusic_checkpoint


def test_setup_voice_takes_known_tools_only() -> None:
    assert voice.setup_params({"tools": ["applio", "separator"]}) == ["separator", "applio"]
    assert voice.setup_params({}) == list(voice.TOOLS)
    with pytest.raises(ValueError, match="tool"):
        voice.setup_params({"tools": ["applio; rm -rf /"]})


def test_stub_setup_voice_reports_each_tool(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)
    job = _run(manager, "setup_voice", {"tools": ["separator", "applio"]}, {})
    assert job.status == "succeeded", job.error
    report = json.loads((manager.out_dir(job) / "setup.json").read_text())
    assert report == {"separator": "ok", "applio": "ok"}


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="needs a POSIX bash (runs on CI)",
)
def test_the_setup_script_keeps_going_when_one_tool_fails(tmp_path: Path) -> None:
    """The real script, with a fake uv and only an unknown tool: no network, nothing installed."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text("#!/bin/sh" + chr(10) + "exit 0" + chr(10))
    (bin_dir / "uv").chmod(0o755)
    status = tmp_path / "setup.json"
    script = Path(__file__).parents[1] / "setup_voice.sh"
    env = {**os.environ, "OMU_TOOLS_DIR": str(tmp_path / "tools"), "STATUS_FILE": str(status),
           "OMU_GPU_LOGS": str(tmp_path / "logs"),  # the install logs (D-203), not /workspace
           "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}  # fmt: skip
    r = subprocess.run(["bash", str(script), "nosuchtool"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(status.read_text()) == {"nosuchtool": "failed"}


def test_a_job_cancelled_while_queued_deletes_the_model(tmp_path: Path) -> None:
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)  # not started: stays queued
    job, _ = manager.submit(
        "convert_voice", {"converter": "applio"}, {"vocal": shas["vocal"], "model": shas["model"]},
        "q",
    )  # fmt: skip
    manager.cancel(job)
    assert job.status == "cancelled"
    assert not store.path(shas["model"]).exists()


def test_a_model_two_jobs_share_stays_until_the_last_one_ends(tmp_path: Path) -> None:
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)
    inputs = {"vocal": shas["vocal"], "model": shas["model"]}
    first, _ = manager.submit("convert_voice", {"converter": "applio"}, inputs, "a")
    second, _ = manager.submit("convert_voice", {"converter": "applio"}, inputs, "b")
    manager.cancel(first)
    assert store.path(shas["model"]).exists()  # the second still needs it
    manager.cancel(second)
    assert not store.path(shas["model"]).exists()


def test_owner_data_an_unclaimed_upload_left_is_deleted(tmp_path: Path) -> None:
    """A refused job (queue full, bad params) still had its model uploaded first."""
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)
    manager.drop_unclaimed({"model": shas["model"], "vocal": shas["vocal"]})
    assert not store.path(shas["model"]).exists()
    assert store.path(shas["vocal"]).exists()  # not the owner's voice: kept for a retry


def test_leftover_training_and_output_folders_are_removed_at_start(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    keep = [tools / "applio" / "logs" / "mute", tools / "seedvc" / "runs" / "other"]
    gone = [
        tools / "applio" / "logs" / "omu_1234abcd",
        tools / "seedvc" / "runs" / "omu_1234abcd",
        tools / "yingmusic" / "outputs" / "abc123",
    ]
    for d in keep + gone:
        d.mkdir(parents=True)
        (d / "x.pth").write_bytes(b"w")
    assert voice.remove_leftovers(tools) == 3
    assert all(d.exists() for d in keep) and not any(d.exists() for d in gone)


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX (runs on CI)")
def test_a_stopped_tool_takes_its_children_with_it(tmp_path: Path) -> None:
    """Applio starts train.py as its own child: a kill must reach it too."""
    from omu_gpu.backends import run_tool

    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time; "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(pid_file)!r}, 'w').write(str(c.pid)); time.sleep(60)"
    )

    async def go() -> bool:
        return await run_tool([sys.executable, "-c", script], asyncio.Event(), timeout_s=2)

    assert asyncio.run(go()) is False
    child = int(pid_file.read_text())
    import time

    time.sleep(0.5)
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)


def test_a_failing_tool_reports_what_it_printed(tmp_path: Path) -> None:
    from omu_gpu.backends import run_tool

    code = "print('Preprocessing failed for model omu_x'); raise SystemExit(1)"
    with pytest.raises(RuntimeError, match="Preprocessing failed"):
        asyncio.run(run_tool([sys.executable, "-c", code], asyncio.Event()))


# --- the owner's uploads a submission never claims (review, work order 2) ---------------------


def _service(tmp_path: Path) -> Any:
    from fastapi.testclient import TestClient

    from omu_gpu.app import create_app
    from tests.test_service import settings

    return TestClient(create_app(settings(tmp_path), background=False))


def _model_and_vocal(c: Any) -> tuple[str, str]:
    from tests.test_service import flac, upload

    model = upload(c, zip_bytes({"model.pth": b"w" * 100, "model.index": b"i" * 100}))
    return model, upload(c, flac(0.5))


def test_a_retry_with_the_same_key_leaves_no_copy_of_the_model(tmp_path: Path) -> None:
    from tests.test_service import AUTH, wait_done

    with _service(tmp_path) as c:
        model, vocal = _model_and_vocal(c)
        body = {
            "kind": "convert_voice",
            "params": {"converter": "applio"},
            "inputs": {"vocal": vocal, "model": model},
            "idempotency_key": "song-1-convert",
        }
        first = c.post("/v1/jobs", json=body, headers=AUTH)
        assert first.status_code == 202, first.text
        assert c.post(f"/v1/jobs/{first.json()['id']}/cancel", headers=AUTH).status_code == 200
        wait_done(c, first.json()["id"])
        model_file = tmp_path / "work" / "blobs" / f"{model}.bin"
        assert not model_file.exists()  # dropped with the cancelled job
        assert _model_and_vocal(c) == (model, vocal)  # the client's retry uploads it again...
        again = c.post("/v1/jobs", json=body, headers=AUTH)
        assert again.status_code == 202, again.text
        assert again.json()["id"] == first.json()["id"]  # ...and gets the earlier job back
        assert not model_file.exists()


def test_a_refused_kind_or_missing_input_leaves_no_copy_of_the_model(tmp_path: Path) -> None:
    from tests.test_service import AUTH

    with _service(tmp_path) as c:
        model, _ = _model_and_vocal(c)
        model_file = tmp_path / "work" / "blobs" / f"{model}.bin"
        bad_kind = {
            "kind": "nope",
            "params": {},
            "inputs": {"model": model},
            "idempotency_key": "refused-1",
        }
        assert c.post("/v1/jobs", json=bad_kind, headers=AUTH).status_code == 400
        assert not model_file.exists()
        model, _ = _model_and_vocal(c)
        missing = {
            "kind": "convert_voice",
            "params": {"converter": "applio"},
            "inputs": {"vocal": "0" * 64, "model": model},
            "idempotency_key": "refused-2",
        }
        assert c.post("/v1/jobs", json=missing, headers=AUTH).status_code == 409
        assert not model_file.exists()


async def until(done: Any, limit_s: float = 5.0) -> None:
    for _ in range(int(limit_s / 0.01)):
        if done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


def test_a_job_cancelled_while_running_leaves_no_outputs(tmp_path: Path) -> None:
    store, shas = _store(tmp_path)

    class Writes(StubBackend):
        async def run(self, job: Job, inputs: Any, out_dir: Path, cancel: asyncio.Event) -> Any:
            (out_dir / "converted.flac").write_bytes(b"the owner's voice")
            await cancel.wait()
            return []

    async def go() -> Path:
        manager = JobManager(tmp_path, Writes(), store.path, 4)
        manager.start()
        job, _ = manager.submit(
            "convert_voice", {"converter": "applio"},
            {"vocal": shas["vocal"], "model": shas["model"]}, "running-1",
        )  # fmt: skip
        await until(lambda: job.status == "running")
        await asyncio.sleep(0.05)
        manager.cancel(job)
        await until(lambda: job.finished_at is not None)
        assert job.status == "cancelled"
        return manager.out_dir(job)

    assert not asyncio.run(go()).exists()


def test_a_job_the_client_gave_up_on_after_it_ended_loses_its_outputs(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)

    async def go() -> None:
        manager = JobManager(tmp_path, StubBackend(), store.path, 4)
        manager.start()
        job, _ = manager.submit("setup_voice", {"tools": ["separator"]}, {}, "ended-1")
        await until(lambda: job.finished_at is not None)
        assert job.status == "succeeded" and manager.out_dir(job).exists()
        manager.cancel(job)
        assert not manager.out_dir(job).exists() and job.outputs == []

    asyncio.run(go())


def test_a_failing_tool_is_named_and_its_paths_are_left_out() -> None:
    from omu_gpu.backends import run_tool

    code = (
        "print('cannot read /workspace/omu-gpu/work/blobs/abc.bin for omu_x'); raise SystemExit(2)"
    )
    with pytest.raises(RuntimeError) as err:
        asyncio.run(run_tool([sys.executable, "-c", code], asyncio.Event(), name="applio"))
    message = str(err.value)
    assert message.startswith("applio failed (2)") and "cannot read" in message
    assert "/workspace" not in message and "abc.bin" not in message


def test_the_blob_sweep_keeps_what_a_queued_job_needs(tmp_path: Path) -> None:
    store, shas = _store(tmp_path)
    manager = JobManager(tmp_path, StubBackend(), store.path, 4)  # not started: stays queued
    manager.submit("convert_voice", {"converter": "applio"}, {"vocal": shas["vocal"],
                   "model": shas["model"]}, "queued-long")  # fmt: skip
    old = time.time() - 10_000
    for sha in shas.values():
        os.utime(store.path(sha), (old, old))
    store.sweep(3600, keep=manager.live_inputs())
    assert store.path(shas["model"]).exists() and store.path(shas["vocal"]).exists()
    store.sweep(3600)
    assert not store.path(shas["model"]).exists()
