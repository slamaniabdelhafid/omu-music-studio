"""bootstrap.py (D-116): one authenticated upload within the window, checksum and safe unpacking,
setup then ACE-Step only then the hand-over, a self-stop when nothing arrives, and no key in any
status or log. Fake commands stand in for setup_pod.sh, start.sh and runpodctl."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import socket
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

KEY = "k" * 64
SPEC = importlib.util.spec_from_file_location(
    "omu_bootstrap", Path(__file__).resolve().parents[1] / "bootstrap.py"
)
assert SPEC and SPEC.loader
bootstrap: ModuleType = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def zipped(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make(tmp_path: Path, **kw: Any) -> Any:
    record = tmp_path / "ran.txt"
    base: dict[str, Any] = {
        "key": KEY,
        "ws": tmp_path / "ws",
        "window_s": 900,
        "setup": py(f"open({str(record)!r}, 'a').write('setup\\n')"),
        "start": py(
            "import os; "
            f"open({str(record)!r}, 'a')"
            ".write('start ' + os.environ.get('ACESTEP_ONLY', '') + '\\n')"
        ),
        "template_start": None,
    }
    return bootstrap.Bootstrap(**(base | kw))


def wait_for(cond: Any, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_a_good_upload_unpacks_and_runs_setup_then_acestep_only(tmp_path: Path) -> None:
    boot = make(tmp_path)
    body = zipped({"start.sh": "echo hi\n", "src/a.py": "x = 1\n"})
    assert boot.receive(body, hashlib.sha256(body).hexdigest()) == (200, "received; setup started")
    wait_for(boot.handed_over.is_set, 30)
    assert (tmp_path / "ws" / "omu-gpu" / "src" / "a.py").read_text() == "x = 1\n"
    assert (tmp_path / "ran.txt").read_text() == "setup\nstart 1\n"  # ACE-Step only, first
    assert boot.phase == "handover" and boot.status()["window_left_s"] is None


def test_only_one_upload_is_accepted(tmp_path: Path) -> None:
    boot = make(tmp_path)
    body = zipped({"a": "1"})
    sha = hashlib.sha256(body).hexdigest()
    assert boot.receive(body, sha)[0] == 200
    assert boot.receive(body, sha)[0] == 409


@pytest.mark.parametrize(
    ("body", "sha", "status", "words"),
    [
        (b"PK not really", "wrong", 400, "checksum mismatch"),
        (b"not a zip", None, 400, "not a zip"),
    ],
)
def test_bad_uploads_are_refused_and_change_nothing(
    tmp_path: Path, body: bytes, sha: str | None, status: int, words: str
) -> None:
    boot = make(tmp_path)
    code, message = boot.receive(body, sha or hashlib.sha256(body).hexdigest())
    assert (code, words in message) == (status, True)
    assert boot.phase == "waiting" and not boot.received


def test_a_zip_cannot_write_outside_its_folder(tmp_path: Path) -> None:
    boot = make(tmp_path)
    body = zipped({"../../evil.sh": "rm -rf /\n"})
    code, message = boot.receive(body, hashlib.sha256(body).hexdigest())
    assert code == 400 and "unsafe path" in message
    assert not (tmp_path / "evil.sh").exists() and not boot.received


def test_the_window_closes_and_the_pod_stops_itself(tmp_path: Path) -> None:
    clock = Clock()
    stopped = tmp_path / "stopped.txt"
    boot = make(
        tmp_path,
        clock=clock,
        stop_commands=(py("import sys; sys.exit(1)"), py(f"open({str(stopped)!r}, 'w')")),
    )
    clock.now += 900
    body = zipped({"a": "1"})
    assert boot.receive(body, hashlib.sha256(body).hexdigest())[0] == 410
    assert "stopped the pod" in boot.expire()
    assert stopped.exists() and boot.phase == "expired"


def test_a_failed_self_stop_is_reported_without_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUNPOD_API_KEY", "rpk-" + "s" * 30)
    boot = make(tmp_path, stop_commands=(py("import sys; sys.exit(2)"),))
    detail = boot.expire()
    assert "stopping the pod failed" in detail and "exit 2" in detail
    assert "rpk-" not in detail


def test_a_failed_setup_is_reported_with_a_redacted_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMU_GPU_API_KEY", KEY)
    boot = make(tmp_path, setup=py(f"print('oops with {KEY}'); import sys; sys.exit(7)"))
    body = zipped({"a": "1"})
    boot.receive(body, hashlib.sha256(body).hexdigest())
    wait_for(lambda: boot.phase == "failed", 30)
    status = boot.status()  # as the server sees it: phase "failed" (S1 retry, 2026-12-12)
    assert status["phase"] == "failed"
    assert KEY not in json.dumps(status)
    assert any("oops with [redacted]" in line for line in status["log_tail"])


def test_keys_are_checked_in_constant_time_and_never_empty(tmp_path: Path) -> None:
    boot = make(tmp_path)
    assert boot.authorised(f"Bearer {KEY}")
    for wrong in (None, "", "Bearer ", f"Bearer {KEY[:-1]}x", KEY + "x"):
        assert not boot.authorised(wrong)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def call(port: int, method: str, path: str, body: bytes | None = None, **headers: str) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=body, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_the_server_answers_then_hands_port_8000_over(tmp_path: Path) -> None:
    import threading

    boot = make(tmp_path)
    port = free_port()
    done = threading.Event()

    def run() -> None:
        bootstrap.serve(boot, port, 0.1)
        done.set()

    threading.Thread(target=run, daemon=True).start()
    wait_for(lambda: _open(port))
    assert call(port, "GET", "/health") == (200, {"ok": True, "bootstrap": True})
    assert call(port, "GET", "/bootstrap/status")[0] == 401
    status, payload = call(port, "GET", "/bootstrap/status", Authorization=f"Bearer {KEY}")
    assert status == 200 and payload["phase"] == "waiting" and payload["window_left_s"] > 0
    body = zipped({"a": "1"})
    assert call(port, "PUT", "/bootstrap/code", body, Authorization="Bearer wrong")[0] == 401
    status, payload = call(
        port,
        "PUT",
        "/bootstrap/code",
        body,
        Authorization=f"Bearer {KEY}",
        **{"X-Sha256": hashlib.sha256(body).hexdigest()},
    )
    assert status == 200
    wait_for(done.is_set, 30)  # hand-over (two Python processes ran): the port is let go
    wait_for(lambda: not _open(port))


def test_an_upload_too_large_is_refused(tmp_path: Path) -> None:
    import threading

    boot = make(tmp_path)
    port = free_port()
    threading.Thread(target=bootstrap.serve, args=(boot, port, 0.1), daemon=True).start()
    wait_for(lambda: _open(port))
    # Refused from the declared length, before reading a byte of the body.
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("PUT", "/bootstrap/code")
    conn.putheader("Authorization", f"Bearer {KEY}")
    conn.putheader("Content-Length", str(bootstrap.MAX_ZIP_BYTES + 1))
    conn.endheaders()
    assert conn.getresponse().status == 413 and not boot.received
    conn.close()
    boot.handed_over.set()  # let the receiver close its port
    wait_for(lambda: not _open(port))


def _open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def test_a_non_numeric_length_is_refused(tmp_path: Path) -> None:
    import http.client
    import threading

    boot = make(tmp_path)
    port = free_port()
    threading.Thread(target=bootstrap.serve, args=(boot, port, 0.1), daemon=True).start()
    wait_for(lambda: _open(port))
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("PUT", "/bootstrap/code")
    conn.putheader("Authorization", f"Bearer {KEY}")
    conn.putheader("Content-Length", "lots")
    conn.endheaders()
    assert conn.getresponse().status == 400 and not boot.received
    conn.close()
    boot.handed_over.set()  # let the receiver close its port
    wait_for(lambda: not _open(port))


def test_a_refused_upload_still_gets_its_answer(tmp_path: Path) -> None:
    """The flaky test of 2026-12-06 (2 failures in 20 suite runs on Windows: ConnectionAbortedError
    in `test_the_server_answers_then_hands_port_8000_over`). The receiver answered a PUT with a
    wrong key (401) without reading the upload. Closing a connection with unread data makes Windows
    send a reset, which can abort the client while it reads the answer. The receiver now reads the
    upload (up to its size limit) before refusing it."""
    import threading

    boot = make(tmp_path)
    port = free_port()
    threading.Thread(target=bootstrap.serve, args=(boot, port, 0.05), daemon=True).start()
    wait_for(lambda: _open(port))
    body = zipped({"a": "x" * 200_000})
    for _ in range(50):
        assert call(port, "PUT", "/bootstrap/code", body, Authorization="Bearer wrong")[0] == 401


def test_a_failed_setup_stops_the_pod_after_the_grace(tmp_path: Path) -> None:
    """Nothing else on the pod would stop it: omu-gpu (and its watchdog) never started."""
    clock = Clock()
    stopped = tmp_path / "stopped.txt"
    boot = make(
        tmp_path,
        clock=clock,
        fail_grace_s=600,
        setup=py("import sys; sys.exit(3)"),
        stop_commands=(py(f"open({str(stopped)!r}, 'w')"),),
    )
    body = zipped({"a": "1"})
    boot.receive(body, hashlib.sha256(body).hexdigest())
    wait_for(lambda: boot.phase == "failed", 30)
    assert not boot.failure_due()  # the server still has 10 minutes to read why
    clock.now += 600
    assert boot.failure_due()
    assert "setup failed; stopped the pod" in boot.stop_pod("setup failed")
    assert stopped.exists() and boot.phase == "failed"  # the reason stays readable


def test_the_server_loop_stops_a_failed_pod(tmp_path: Path) -> None:
    clock = Clock()
    stopped = tmp_path / "stopped.txt"
    boot = make(
        tmp_path,
        clock=clock,
        fail_grace_s=0,
        setup=py("import sys; sys.exit(3)"),
        stop_commands=(py(f"open({str(stopped)!r}, 'w')"),),
    )
    body = zipped({"a": "1"})
    boot.receive(body, hashlib.sha256(body).hexdigest())
    wait_for(lambda: boot.phase == "failed", 30)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    bootstrap.serve(boot, port, poll_s=0.05)  # returns once it has stopped the pod
    assert stopped.exists()


def test_the_status_counts_acestep_s_own_checkpoints_folder_and_names_the_newest_file(
    tmp_path: Path,
) -> None:
    """ACE-Step's server saves to <checkout>/checkpoints, not ACESTEP_CHECKPOINTS_DIR (its
    startup_model_init.py at the pinned commit); the counter watched /workspace/models only
    (S1, 2026-12-12). A partial file counts, with its real name."""
    boot = make(tmp_path)
    ckpt = tmp_path / "ws" / "ACE-Step-1.5" / "checkpoints"
    (ckpt / "vae").mkdir(parents=True)
    (ckpt / "vae" / "diffusion_pytorch_model.safetensors").write_bytes(b"x" * 3_000_000)
    part = ckpt / ".cache" / "huggingface" / "download" / "acestep-5Hz-lm-1.7B"
    part.mkdir(parents=True)
    newest = part / "model.safetensors.0123456789abcdef0123456789abcdef.incomplete"
    newest.write_bytes(b"x" * 2_000_000)
    st = boot.status()
    assert st["acestep_gb"] == 0.01  # 5 MB, in GB as Hugging Face counts (1e9)
    assert st["newest"] == {
        "name": "acestep-5Hz-lm-1.7B/model.safetensors",
        "gb": 0.0,
        "partial": True,
    }


def test_the_status_carries_the_download_log_size_and_its_last_lines_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMU_GPU_API_KEY", "s" * 40)
    boot = make(tmp_path)
    logs = tmp_path / "ws" / "logs"
    logs.mkdir(parents=True)
    text = "model download: try 1 of 3\n 10%|#  | 0.4G/3.7G\r 20%|## | 0.7G/3.7G " + "s" * 40
    (logs / "acestep-download.log").write_bytes(text.encode())
    st = boot.status()
    assert st["acestep_log_bytes"] == len(text.encode())
    assert st["acestep_tail"][-1].startswith(" 20%|## | 0.7G/3.7G [redacted]")
    assert "s" * 40 not in json.dumps(st)


def test_no_checkpoints_yet_is_zero_not_an_error(tmp_path: Path) -> None:
    st = make(tmp_path).status()
    assert (st["acestep_gb"], st["newest"], st["acestep_log_bytes"], st["acestep_tail"]) == (
        0.0,
        None,
        0,
        [],
    )


def test_a_failed_start_shows_the_last_20_lines_of_its_log_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1 retry, 2026-12-12: 'ACE-Step did not start:' with nothing after it. Once the phase is
    'failed' the status picked no log at all. Now: the failed step's last 20 lines, keys blanked,
    progress bars split at \\r."""
    monkeypatch.setenv("OMU_GPU_API_KEY", KEY)
    lines = [f"line {i}" for i in range(1, 26)]
    code = (
        "import sys; "
        f"sys.stdout.write({chr(10).join(lines)!r} + '\\n'); "
        "sys.stdout.write(' 10%|# | 1/28\\r 20%|## | 2/28\\n'); "
        f"print('ValueError: hf_transfer is not available {KEY}'); sys.exit(1)"
    )
    boot = make(tmp_path, start=py(code))
    body = zipped({"a": "1"})
    boot.receive(body, hashlib.sha256(body).hexdigest())
    wait_for(lambda: boot.phase == "failed", 30)
    st = boot.status()
    assert st["detail"] == "ACE-Step did not start" and st["exit_code"] == 1
    assert len(st["log_tail"]) == 20
    assert st["log_tail"][-1] == "ValueError: hf_transfer is not available [redacted]"
    assert st["log_tail"][-2] == " 20%|## | 2/28" and st["log_tail"][0] == "line 9"
    assert KEY not in json.dumps(st)
