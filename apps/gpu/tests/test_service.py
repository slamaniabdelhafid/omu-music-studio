"""omu-gpu on CPU with the stub backend: auth and lockout, chunked resumable uploads,
idempotent jobs, range downloads, cancel and delete, temp cleanup, and the idle watchdog."""

from __future__ import annotations

import hashlib
import io
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from omu_gpu.app import create_app
from omu_gpu.backends import StubBackend
from omu_gpu.config import Settings
from omu_gpu.jobs import JobManager

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}


def settings(tmp_path: Path, **kw: object) -> Settings:
    base: dict[str, object] = {
        "api_key": KEY,
        "work_dir": tmp_path / "work",
        "backend": "stub",
        "chunk_bytes": 64 * 1024,
        "max_blob_bytes": 1024 * 1024,
    }
    return Settings(**{**base, **kw})  # type: ignore[arg-type]


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(settings(tmp_path), background=False)
    with TestClient(app) as c:
        yield c


def flac(seconds: float = 1.0) -> bytes:
    """Noise, so it stays large enough to need several 64 KiB chunks."""
    x = (0.2 * np.random.default_rng(1).standard_normal(int(44_100 * seconds))).astype("float32")
    buf = io.BytesIO()
    sf.write(buf, np.stack([x, x], 1), 44_100, format="FLAC", subtype="PCM_16")
    return buf.getvalue()


def upload(c: TestClient, data: bytes, chunk: int = 64 * 1024) -> str:
    sha = hashlib.sha256(data).hexdigest()
    for start in range(0, len(data), chunk):
        part = data[start : start + chunk]
        r = c.put(
            f"/v1/blobs/{sha}",
            content=part,
            headers={**AUTH, "Content-Range": f"bytes {start}-{start + len(part) - 1}/{len(data)}"},
        )
        assert r.status_code == 200, r.text
    return sha


def wait_done(c: TestClient, job_id: str, timeout: float = 10) -> dict[str, object]:
    end = time.time() + timeout
    while time.time() < end:
        job = c.get(f"/v1/jobs/{job_id}", headers=AUTH).json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return dict(job)
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_health_is_open_but_says_nothing(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_everything_else_needs_the_key(client: TestClient) -> None:
    for path in ("/v1/status", "/v1/temp", "/v1/jobs/" + "0" * 32):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/v1/status", headers=AUTH).status_code == 200


def test_repeated_failures_lock_the_client_out(client: TestClient) -> None:
    for _ in range(10):
        client.get("/v1/status", headers={"Authorization": "Bearer nope"})
    r = client.get("/v1/status", headers=AUTH)
    assert r.status_code == 429  # even the right key, while locked out


def test_uploads_resume_and_are_verified(client: TestClient) -> None:
    data = flac(2.0)
    sha = hashlib.sha256(data).hexdigest()
    first = data[: 64 * 1024]
    r = client.put(
        f"/v1/blobs/{sha}",
        content=first,
        headers={**AUTH, "Content-Range": f"bytes 0-{len(first) - 1}/{len(data)}"},
    )
    assert r.json() == {"received": len(first), "complete": False}
    # The connection drops; the client asks where to resume.
    head = client.head(f"/v1/blobs/{sha}", headers=AUTH)
    assert head.headers["Upload-Offset"] == str(len(first))
    # A chunk at the wrong offset is refused.
    r = client.put(
        f"/v1/blobs/{sha}",
        content=b"x" * 10,
        headers={**AUTH, "Content-Range": f"bytes 0-9/{len(data)}"},
    )
    assert r.status_code == 409
    rest = data[len(first) :]
    for start in range(len(first), len(data), 64 * 1024):
        part = data[start : start + 64 * 1024]
        client.put(
            f"/v1/blobs/{sha}",
            content=part,
            headers={**AUTH, "Content-Range": f"bytes {start}-{start + len(part) - 1}/{len(data)}"},
        )
    assert rest
    head = client.head(f"/v1/blobs/{sha}", headers=AUTH)
    assert head.headers["Upload-Complete"] == "true"


@pytest.mark.parametrize(
    ("data", "status"),
    [(b"RIFF" + b"\0" * 100, 422), (b"not audio at all, just text" * 10, 415)],
)
def test_wrong_hash_or_non_audio_is_rejected(client: TestClient, data: bytes, status: int) -> None:
    sha = hashlib.sha256(data).hexdigest() if status == 415 else "0" * 64
    r = client.put(
        f"/v1/blobs/{sha}",
        content=data,
        headers={**AUTH, "Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"},
    )
    assert r.status_code == status
    assert client.head(f"/v1/blobs/{sha}", headers=AUTH).status_code == 404


def test_size_limits(client: TestClient) -> None:
    sha = "a" * 64
    big = f"bytes 0-9/{2 * 1024 * 1024}"
    assert (
        client.put(f"/v1/blobs/{sha}", content=b"x" * 10, headers={**AUTH, "Content-Range": big})
    ).status_code == 413
    huge_chunk = b"x" * (64 * 1024 + 1)
    r = client.put(
        f"/v1/blobs/{sha}",
        content=huge_chunk,
        headers={**AUTH, "Content-Range": f"bytes 0-{len(huge_chunk) - 1}/{len(huge_chunk)}"},
    )
    assert r.status_code == 413


def test_job_round_trip_with_range_download_and_delete(client: TestClient) -> None:
    body = {
        "kind": "generate",
        "params": {"duration_s": 3, "seed": 7},
        "idempotency_key": "take-1-abc",
    }
    first = client.post("/v1/jobs", json=body, headers=AUTH).json()
    again = client.post("/v1/jobs", json=body, headers=AUTH).json()
    assert again["id"] == first["id"]  # a retried submit never runs twice
    job = wait_done(client, first["id"])
    assert job["status"] == "succeeded"
    [out] = job["outputs"]  # type: ignore[misc]
    assert out["name"] == "take.flac" and out["duration_s"] == pytest.approx(3.0)
    # Download in 4 KiB ranges and reassemble, as the PC does through the 100 s proxy.
    got = b""
    while len(got) < out["bytes"]:
        r = client.get(
            f"/v1/jobs/{first['id']}/outputs/take.flac",
            headers={**AUTH, "Range": f"bytes={len(got)}-{len(got) + 4095}"},
        )
        assert r.status_code == 206
        got += r.content
    assert hashlib.sha256(got).hexdigest() == out["sha256"]
    # Only names from the manifest are served.
    assert (
        client.get(f"/v1/jobs/{first['id']}/outputs/..%2F..%2Fx", headers=AUTH).status_code == 404
    )
    assert client.get("/v1/temp", headers=AUTH).json()["job_bytes"] > 0
    assert client.delete(f"/v1/jobs/{first['id']}", headers=AUTH).status_code == 204
    assert client.get(f"/v1/jobs/{first['id']}", headers=AUTH).status_code == 404
    assert client.get("/v1/temp", headers=AUTH).json()["job_bytes"] == 0


def test_separate_needs_its_input_uploaded_first(client: TestClient) -> None:
    sha = hashlib.sha256(b"missing").hexdigest()
    body = {"kind": "separate", "inputs": {"audio": sha}, "idempotency_key": "stems-1-xyz"}
    assert client.post("/v1/jobs", json=body, headers=AUTH).status_code == 409
    sha = upload(client, flac(1.0))
    body["inputs"] = {"audio": sha}
    job = wait_done(client, client.post("/v1/jobs", json=body, headers=AUTH).json()["id"])
    assert sorted(o["name"] for o in job["outputs"]) == [  # type: ignore[attr-defined]
        "bass.flac",
        "drums.flac",
        "other.flac",
        "vocals.flac",
    ]


def test_cancel_stops_a_running_job(tmp_path: Path) -> None:
    app = create_app(settings(tmp_path), backend=StubBackend(delay_s=5), background=False)
    with TestClient(app) as c:
        body = {"kind": "generate", "params": {}, "idempotency_key": "slow-take-1"}
        job = c.post("/v1/jobs", json=body, headers=AUTH).json()
        time.sleep(0.2)
        c.post(f"/v1/jobs/{job['id']}/cancel", headers=AUTH)
        assert wait_done(c, job["id"], timeout=3)["status"] == "cancelled"


def test_queue_full_is_429(tmp_path: Path) -> None:
    app = create_app(
        settings(tmp_path, queue_max=1), backend=StubBackend(delay_s=5), background=False
    )
    with TestClient(app) as c:
        codes = [
            c.post(
                "/v1/jobs",
                json={"kind": "generate", "idempotency_key": f"take-{i}-qq"},
                headers=AUTH,
            ).status_code
            for i in range(4)
        ]
        assert 429 in codes


def test_startup_wipes_leftover_temp_files(tmp_path: Path) -> None:
    leftover = tmp_path / "work" / "jobs" / "old" / "take.flac"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"x")
    create_app(settings(tmp_path), background=False)
    assert not leftover.exists()


async def test_watchdog_stops_an_idle_pod_once_and_never_a_busy_one(tmp_path: Path) -> None:
    from omu_gpu.blobs import BlobStore
    from omu_gpu.watchdog import Watchdog

    now = [1000.0]
    calls: list[list[str]] = []

    async def runner(cmd: list[str]) -> tuple[int, str]:
        calls.append(cmd)
        return 0, ""

    blobs = BlobStore(tmp_path / "b", 10)
    jobs = JobManager(tmp_path, StubBackend(), blobs.path, 4)
    jobs.last_activity = now[0]
    dog = Watchdog(
        jobs,
        blobs,
        idle_stop_minutes=3,
        max_session_minutes=60,
        stop_commands=[("runpodctl", "pod", "stop", "$RUNPOD_POD_ID")],
        job_ttl_s=7200,
        runner=runner,
        clock=lambda: now[0],
    )
    now[0] += 120
    assert await dog.tick() is None and calls == []
    # A job in flight keeps the pod up however long it takes.
    jobs.submit("generate", {}, {}, "busy-job-1")
    now[0] += 600
    assert await dog.tick() is None and calls == []
    jobs.jobs.clear()
    jobs.last_activity = now[0]
    now[0] += 181
    assert await dog.tick() == "idle for 3 minutes"
    import os

    assert calls == [["runpodctl", "pod", "stop", os.path.expandvars("$RUNPOD_POD_ID")]]
    await dog.tick()
    assert len(calls) == 1  # asked once


async def test_watchdog_session_cap(tmp_path: Path) -> None:
    from omu_gpu.blobs import BlobStore
    from omu_gpu.watchdog import Watchdog

    now = [0.0]
    calls: list[list[str]] = []

    async def runner(cmd: list[str]) -> tuple[int, str]:
        calls.append(cmd)
        return 1, "Error: forbidden"  # e.g. the pod's key may not stop the pod

    blobs = BlobStore(tmp_path / "b", 10)
    jobs = JobManager(tmp_path, StubBackend(), blobs.path, 4)
    dog = Watchdog(
        jobs,
        blobs,
        idle_stop_minutes=15,
        max_session_minutes=2,
        stop_commands=[("stop",)],
        job_ttl_s=7200,
        runner=runner,
        clock=lambda: now[0],
    )
    jobs.submit("generate", {}, {}, "busy-job-2")  # busy, yet the session cap still applies
    now[0] = 121
    assert await dog.tick() == "session reached 2 minutes"
    assert dog.stop_requested == "session reached 2 minutes; stop command failed (exit code 1)"
    assert dog.stop_failed == "`stop` exited with 1: Error: forbidden"


def test_finished_jobs_are_swept_after_the_ttl(tmp_path: Path) -> None:
    app = create_app(settings(tmp_path), background=False)
    with TestClient(app) as c:
        body = {"kind": "generate", "params": {"duration_s": 1}, "idempotency_key": "ttl-take-1"}
        job = wait_done(c, c.post("/v1/jobs", json=body, headers=AUTH).json()["id"])
        manager: JobManager = app.state.jobs
        manager.jobs[str(job["id"])].finished_at = time.time() - 3 * 3600
        assert manager.sweep(2 * 3600) == 1
        assert c.get("/v1/temp", headers=AUTH).json() == {"job_bytes": 0, "jobs": 0}


async def test_the_watchdog_uses_the_current_runpodctl_form_and_reports_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A real subprocess with a fake `runpodctl` that fails like a refused pod key, and one
    that is missing entirely. The key never reaches the log."""
    import logging
    import os
    import sys

    from omu_gpu.blobs import BlobStore
    from omu_gpu.config import Settings as GpuSettings
    from omu_gpu.watchdog import Watchdog, run_command

    # The v2 API stop comes first (D-147, tests/test_selfstop.py); runpodctl is the fallback.
    assert GpuSettings(api_key=KEY).stop_commands[1:] == (
        ("runpodctl", "stop", "pod", "$RUNPOD_POD_ID"),  # 1.x, what session 1's pod had
        ("runpodctl", "pod", "stop", "$RUNPOD_POD_ID"),  # 3.x
    )
    fake = tmp_path / "fake_runpodctl.py"
    fake.write_text(
        "import os, sys\n"
        "print('args:', ' '.join(sys.argv[1:]))\n"
        "print('Error: 403 forbidden for key', os.environ.get('RUNPOD_API_KEY'))\n"
        "sys.exit(3)\n"
    )
    monkeypatch.setenv("RUNPOD_POD_ID", "pod123")
    monkeypatch.setenv("RUNPOD_API_KEY", "rp-pod-scoped-secret-value")
    now = [0.0]
    blobs = BlobStore(tmp_path / "b", 10)
    jobs = JobManager(tmp_path, StubBackend(), blobs.path, 4)
    jobs.last_activity = 0.0
    dog = Watchdog(
        jobs,
        blobs,
        idle_stop_minutes=3,
        max_session_minutes=60,
        stop_commands=[(sys.executable, str(fake), "pod", "stop", "$RUNPOD_POD_ID")],
        job_ttl_s=7200,
        runner=run_command,
        clock=lambda: now[0],
    )
    now[0] = 181
    with caplog.at_level(logging.ERROR):
        await dog.tick()
    assert dog.stop_failed is not None
    assert "exited with 3" in dog.stop_failed and "args: pod stop pod123" in dog.stop_failed
    assert "rp-pod-scoped-secret-value" not in dog.stop_failed + caplog.text
    assert "[redacted]" in dog.stop_failed

    missing = await run_command(["runpodctl-that-does-not-exist", "pod", "stop", "x"])
    assert missing[0] == 127 and "command not found" in missing[1]
    assert os.environ["RUNPOD_POD_ID"] == "pod123"


def test_status_publishes_a_failed_stop_for_the_pc(tmp_path: Path) -> None:
    app = create_app(settings(tmp_path), background=False)
    with TestClient(app) as c:
        app.state.watchdog.stop_failed = (
            "`runpodctl pod stop $RUNPOD_POD_ID` exited with 1: forbidden"
        )
        st = c.get("/v1/status", headers=AUTH).json()
        assert st["stop_failed"].startswith("`runpodctl pod stop")


FAKE_RUNPODCTL = """import os, sys
version = os.environ["FAKE_RUNPODCTL_VERSION"]
args = sys.argv[1:]
with open(os.environ["FAKE_RUNPODCTL_CALLS"], "a") as f:
    f.write(" ".join(args) + chr(10))
if version == "1.14.15" and args[:2] == ["stop", "pod"]:
    print("pod", args[2], "stopped"); sys.exit(0)
if version == "3.0.1" and args[:2] == ["pod", "stop"]:
    print("stopped", args[2]); sys.exit(0)
if version == "forbidden":
    print("Error: 403 for key", os.environ.get("RUNPOD_API_KEY")); sys.exit(1)
print("Error: unknown command", repr(args[0])); sys.exit(1)
"""


@pytest.mark.parametrize(
    ("version", "calls", "failed"),
    [
        ("1.14.15", ["stop pod pod123"], False),  # session 1's pod: the first form works
        ("3.0.1", ["stop pod pod123", "pod stop pod123"], False),  # falls back to the 3.x form
        ("forbidden", ["stop pod pod123", "pod stop pod123"], True),  # both fail: report
    ],
)
async def test_the_watchdog_tries_the_1x_form_then_the_3x_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str, calls: list[str], failed: bool
) -> None:
    """D-074, with a real subprocess standing in for runpodctl 1.14.15, 3.0.1, or a refused key."""
    import sys

    from omu_gpu.blobs import BlobStore
    from omu_gpu.config import Settings as GpuSettings
    from omu_gpu.watchdog import Watchdog, run_command

    fake = tmp_path / "runpodctl.py"
    fake.write_text(FAKE_RUNPODCTL)
    log_file = tmp_path / "calls.txt"
    monkeypatch.setenv("FAKE_RUNPODCTL_VERSION", version)
    monkeypatch.setenv("FAKE_RUNPODCTL_CALLS", str(log_file))
    monkeypatch.setenv("RUNPOD_POD_ID", "pod123")
    monkeypatch.setenv("RUNPOD_API_KEY", "rp-pod-scoped-secret-value")
    # The real default forms, with the fake standing in for the runpodctl binary.
    forms = [
        (sys.executable, str(fake), *cmd[1:])
        for cmd in GpuSettings(api_key=KEY).stop_commands
        if cmd[0] == "runpodctl"  # the runpodctl fallback forms; the v2 stop has its own test
    ]
    now = [0.0]
    blobs = BlobStore(tmp_path / "b", 10)
    jobs = JobManager(tmp_path, StubBackend(), blobs.path, 4)
    jobs.last_activity = 0.0
    dog = Watchdog(
        jobs,
        blobs,
        idle_stop_minutes=3,
        max_session_minutes=60,
        stop_commands=forms,
        job_ttl_s=7200,
        runner=run_command,
        clock=lambda: now[0],
    )
    now[0] = 181
    assert await dog.tick() == "idle for 3 minutes"
    assert log_file.read_text().splitlines() == calls
    if not failed:
        assert dog.stop_failed is None and dog.stop_requested == "idle for 3 minutes"
        return
    assert dog.stop_failed is not None
    first, second = dog.stop_failed.split("; then ")
    assert "stop pod $RUNPOD_POD_ID` exited with 1" in first
    assert "pod stop $RUNPOD_POD_ID` exited with 1" in second
    assert "rp-pod-scoped-secret-value" not in dog.stop_failed
    assert dog.stop_requested == "idle for 3 minutes; stop command failed (exit code 1)"
    await dog.tick()
    assert len(log_file.read_text().splitlines()) == 2  # asked once, not every minute


def test_status_reads_dont_reset_the_idle_timer_but_real_work_does(tmp_path: Path) -> None:
    """D-113/D-115 (5c): the server's guard polls /v1/status every few minutes. If that counted
    as activity, the pod's own idle stop could never fire while the server runs."""
    app = create_app(settings(tmp_path), background=False)
    jobs = app.state.jobs
    with TestClient(app) as c:
        # A monotonic clock counts from boot (31 s on a fresh CI runner): stay relative to it.
        before = time.monotonic() - 1000
        jobs.last_activity = before
        assert c.get("/v1/status", headers=AUTH).status_code == 200
        assert c.get("/v1/temp", headers=AUTH).status_code == 200
        assert jobs.last_activity == before
        c.head(f"/v1/blobs/{'0' * 64}", headers=AUTH)  # real work: checking an upload
        assert jobs.last_activity > before


def test_the_pods_idle_stop_defaults_to_35_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's guard stops after 30 idle minutes; the pod's own stop comes 5 later, as the
    net for when the server can't act (D-115)."""
    monkeypatch.setenv("OMU_GPU_API_KEY", KEY)
    monkeypatch.delenv("OMU_GPU_IDLE_STOP_MINUTES", raising=False)
    assert Settings.from_env().idle_stop_minutes == 35


def test_the_model_named_is_the_one_ace_step_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    """S1 2026-12-12: ACE-Step loaded acestep-v15-turbo (2B) while we named xl-turbo. The name
    we send and record is now the one that runs (D-168)."""
    monkeypatch.setenv("OMU_GPU_API_KEY", KEY)
    monkeypatch.delenv("ACESTEP_DIT_MODEL", raising=False)
    assert Settings.from_env().acestep_model == "acestep-v15-turbo"
    assert Settings(api_key=KEY).acestep_model == "acestep-v15-turbo"


def test_the_pods_session_cap_leaves_room_for_the_servers_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of D-115: the server lets a running song finish up to 180 + 15 minutes; the pod's
    own cap (200) must not cut that short."""
    monkeypatch.setenv("OMU_GPU_API_KEY", KEY)
    monkeypatch.delenv("OMU_GPU_MAX_SESSION_MINUTES", raising=False)
    assert Settings.from_env().max_session_minutes == 200


def test_status_says_how_long_ago_the_last_real_work_was(tmp_path: Path) -> None:
    """D-146: the server's guard reads this, so GPU work that isn't a song (the bench, batch
    stems, a Studio separation) keeps the pod from an idle stop."""
    app = create_app(settings(tmp_path), background=False)
    with TestClient(app) as c:
        app.state.jobs.last_activity = time.monotonic() - 120
        age = c.get("/v1/status", headers=AUTH).json()["last_work_age_s"]
        assert 119 <= age <= 125


def test_status_reports_the_model_ace_step_has_loaded(tmp_path: Path) -> None:
    """D-146: the model check. The stub backend has no ACE-Step, so it says so."""
    app = create_app(settings(tmp_path), background=False)
    with TestClient(app) as c:
        st = c.get("/v1/status", headers=AUTH).json()
        assert st["acestep"] == {
            "loaded_model": None,
            "loaded_lm_model": None,
            "error": "stub backend",
        }
