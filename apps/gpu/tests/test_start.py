# ruff: noqa: S603, S607  (the tests run the real start.sh with the system bash on purpose)
"""start.sh (D-111): ACE-Step counts as running only when the process start.sh started answers an
authenticated call; a foreign listener on the port (nginx on 8001 in RunPod's template) is an
error, never "reused"; models load at startup (ACESTEP_NO_INIT=false) and "ready" means loaded.
Runs the real script with bash; fake uv, ACE-Step and omu-gpu stand in for the GPU parts."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

START = Path(__file__).resolve().parents[1] / "start.sh"
KEY = "k" * 64
needs_posix = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("ss") is None,
    reason="needs a POSIX bash and ss",
)

FAKE_SERVER = r"""
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if any(a.endswith("fetch_models.py") for a in sys.argv):  # D-166: the download step
    with open(os.environ["FAKE_CALLS"], "a") as f:
        f.write(json.dumps({"role": "fetch", "dest": sys.argv[-1], "cwd": os.getcwd()}) + "\n")
    print("model download: try 1 of 3", flush=True)
    if os.environ.get("FAKE_FETCH_FAIL"):
        print("model download: ValueError: Fast download using 'hf_transfer' is enabled",
              flush=True)
        print("model download: failed 3 times", flush=True)
        sys.exit(1)
    print("model download: complete", flush=True)
    sys.exit(0)
role = "acestep" if "acestep-api" in sys.argv else "omu-gpu"
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps({"role": role, "port": os.environ.get("ACESTEP_API_PORT"),
                        "no_init": os.environ.get("ACESTEP_NO_INIT"),
                        "lm": os.environ.get("ACESTEP_LM_MODEL_PATH"),
                        "url": os.environ.get("ACESTEP_URL"),
                        "dit": os.environ.get("ACESTEP_DIT_MODEL")}) + "\n")
if role == "omu-gpu":
    with open(os.environ["FAKE_OMU_PID"], "w") as f:
        f.write(str(os.getpid()))
port = int(os.environ["ACESTEP_API_PORT"] if role == "acestep" else os.environ["OMU_GPU_PORT"])
key = os.environ.get("ACESTEP_API_KEY", "")
ready_at = time.monotonic() + float(os.environ.get("FAKE_LOAD_S", "0"))

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body=b"{}"):
        self.send_response(code); self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        self._send(200, b'{"ok":true}' if role == "omu-gpu" else b"{}")
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        ok = self.headers.get("Authorization") == f"Bearer {key}"
        self._send(200 if ok else 401)

srv = ThreadingHTTPServer(("127.0.0.1", port), H)
print("Uvicorn running", flush=True)
if role == "acestep":
    if os.environ.get("FAKE_DIE"):
        sys.exit(3)
    if os.environ.get("ACESTEP_NO_INIT") == "false":
        time.sleep(max(0.0, ready_at - time.monotonic()))
        print("All models initialized successfully!", flush=True)
    else:
        print("Models will be lazy-loaded on first request", flush=True)
srv.serve_forever()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def ws(tmp_path: Path) -> Iterator[Path]:
    w = tmp_path / "ws"
    for d in ("bin", "ACE-Step-1.5", ".omu", "logs", "models"):
        (w / d).mkdir(parents=True)
    (w / ".omu" / "acestep.key").write_text(KEY + "\n")
    (w / "fake_server.py").write_text(FAKE_SERVER)
    uv = w / "bin" / "uv"
    uv.write_text(f'#!/usr/bin/env bash\nexec python3 "{w}/fake_server.py" "$@"\n')
    uv.chmod(0o755)
    yield w
    for pid_file in (w / ".omu" / "acestep.pid", w / "omu.pid"):
        if pid_file.exists() and pid_file.read_text().strip():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGTERM)
            except ProcessLookupError:
                pass


def start(ws: Path, ace_port: int, omu_port: int, **extra: str) -> subprocess.CompletedProcess[str]:
    env = os.environ | {
        "OMU_WS": str(ws),
        "OMU_GPU_API_KEY": "g" * 40,
        "ACESTEP_PORT": str(ace_port),
        "OMU_GPU_PORT": str(omu_port),
        "OMU_START_POLL_S": "0.2",
        "FAKE_CALLS": str(ws / "calls.jsonl"),
        "FAKE_OMU_PID": str(ws / "omu.pid"),
        **extra,
    }
    try:
        return subprocess.run(
            ["bash", str(START)], capture_output=True, text=True, env=env, timeout=30, check=False
        )
    except subprocess.TimeoutExpired as exc:  # say what the script printed, not just "timeout"
        msg = f"start.sh hung; it printed:\n{exc.stdout!r}\n{exc.stderr!r}"
        raise AssertionError(msg) from exc


def calls(ws: Path) -> list[dict[str, str | None]]:
    import json

    path = ws / "calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@needs_posix
def test_starts_acestep_with_models_loaded_and_points_omu_gpu_at_it(ws: Path) -> None:
    ace, omu = free_port(), free_port()
    out = start(ws, ace, omu, FAKE_LOAD_S="1")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "started ACE-Step (pid" in out.stdout
    assert "models loaded" in out.stdout
    assert f"omu-gpu is listening on :{omu}" in out.stdout
    fetch_call, ace_call, omu_call = calls(ws)
    # The models first, with retries, into ACE-Step's own checkpoints folder (D-166).
    assert fetch_call == {
        "role": "fetch",
        "dest": str(ws / "ACE-Step-1.5" / "checkpoints"),
        "cwd": str(ws / "ACE-Step-1.5"),
    }
    assert ace_call == {
        "role": "acestep",
        "port": str(ace),
        "no_init": "false",
        "lm": "acestep-5Hz-lm-1.7B",
        "url": None,
        "dit": None,  # ACE-Step itself gets no model name: it loads its default (D-168)
    }
    assert omu_call["role"] == "omu-gpu" and omu_call["url"] == f"http://127.0.0.1:{ace}"
    assert omu_call["dit"] == "acestep-v15-turbo"  # what ACE-Step loads (S1 2026-12-12, D-168)
    assert KEY not in out.stdout + out.stderr
    # The pid file names ACE-Step's own process, not a shell that started it.
    pid = (ws / ".omu" / "acestep.pid").read_text().strip()
    assert "acestep-api" in Path(f"/proc/{pid}/cmdline").read_bytes().decode().replace("\0", " ")


@needs_posix
def test_a_running_acestep_from_this_script_is_reused(ws: Path) -> None:
    ace, omu = free_port(), free_port()
    assert start(ws, ace, omu).returncode == 0
    again = start(ws, ace, omu)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "started by this script) is already running" in again.stdout
    assert [c["role"] for c in calls(ws)] == ["fetch", "acestep", "omu-gpu", "omu-gpu"]


@needs_posix
def test_a_foreign_listener_on_the_port_is_an_error_not_reused(ws: Path) -> None:
    class Nginx(BaseHTTPRequestHandler):
        def log_message(self, *a: object) -> None:
            pass

        def do_GET(self) -> None:  # answers /health like the template's nginx did
            self.send_response(200)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Nginx)
    Thread(target=srv.serve_forever, daemon=True).start()
    try:
        out = start(ws, srv.server_address[1], free_port())
    finally:
        srv.shutdown()
    assert out.returncode == 1
    assert "in use by another program" in out.stdout
    assert "reusing" not in out.stdout
    assert calls(ws) == []  # nothing launched


@needs_posix
def test_acestep_stopping_early_fails_at_once(ws: Path) -> None:
    out = start(ws, free_port(), free_port(), FAKE_DIE="1")
    assert out.returncode == 1
    assert "ACE-Step stopped before it was ready" in out.stdout


@needs_posix
def test_not_ready_in_time_fails(ws: Path) -> None:
    began = time.monotonic()
    out = start(ws, free_port(), free_port(), FAKE_LOAD_S="30", OMU_START_WAIT_S="1")
    assert out.returncode == 1
    assert "was not ready after" in out.stdout
    assert time.monotonic() - began < 20


def test_the_script_has_no_fixed_port_and_no_key_on_a_command_line() -> None:
    code = [line for line in START.read_text().splitlines() if not line.lstrip().startswith("#")]
    text = "\n".join(code)
    assert "8001" not in text
    assert "ACESTEP_NO_INIT=false" in text
    # The only place the key is written is the header file, never a curl argument.
    assert [line for line in code if "Bearer" in line] == [
        'printf \'Authorization: Bearer %s\\n\' "$ACESTEP_API_KEY" >"$HDR"'
    ]


@needs_posix
def test_acestep_only_stops_before_omu_gpu(ws: Path) -> None:
    """D-116: the bootstrap receiver still holds port 8000, so its first run stops here."""
    out = start(ws, free_port(), free_port(), ACESTEP_ONLY="1")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "models loaded" in out.stdout and "not starting omu-gpu yet" in out.stdout
    assert [c["role"] for c in calls(ws)] == ["fetch", "acestep"]


@needs_posix
def test_a_failed_model_download_stops_before_acestep_starts(ws: Path) -> None:
    out = start(ws, free_port(), free_port(), FAKE_FETCH_FAIL="1")
    assert out.returncode == 1
    assert "ACE-Step's models could not be downloaded" in out.stdout
    assert "failed 3 times" in out.stdout  # the download log's last lines
    assert [c["role"] for c in calls(ws)] == ["fetch"]


@needs_posix
def test_a_failing_download_reaches_the_server_with_its_reason(ws: Path) -> None:
    """End to end on the pod's side (S1 retry, 2026-12-12): the real start.sh under the real
    receiver; the download fails; the status the server reads carries the reason, not nothing."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("omu_bootstrap", START.parent / "bootstrap.py")
    assert spec and spec.loader
    bootstrap = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bootstrap)
    env = {
        "OMU_WS": str(ws),
        "OMU_GPU_API_KEY": "g" * 40,
        "ACESTEP_PORT": str(free_port()),
        "OMU_GPU_PORT": str(free_port()),
        "OMU_START_POLL_S": "0.2",
        "FAKE_CALLS": str(ws / "calls.jsonl"),
        "FAKE_OMU_PID": str(ws / "omu.pid"),
        "FAKE_FETCH_FAIL": "1",
    }
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        boot = bootstrap.Bootstrap(
            key=KEY,
            ws=ws,
            window_s=900,
            setup=["true"],
            start=["bash", str(START)],
            template_start=None,
        )
        boot.pipeline()
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    st = boot.status()
    assert st["phase"] == "failed" and st["detail"] == "ACE-Step did not start"
    tail = "\n".join(st["log_tail"])
    assert "ACE-Step's models could not be downloaded" in tail
    assert "ValueError: Fast download using 'hf_transfer' is enabled" in tail
    assert "failed 3 times" in tail and "g" * 40 not in tail
