"""The pod's first program (step 5, design choice 1A, D-116): receive OMU's GPU code once, then
set up and start the GPU service. Standard library only: it runs before anything is installed.

`gpu.py session start` creates the pod with this file (gzip + base64) in OMU_BOOTSTRAP and a
start command that unpacks and runs it. Then:

1. It starts the template's own start script (/start.sh) in the background, so nginx and the
   web terminal stay available for debugging.
2. It listens on port 8000 (RunPod's HTTPS proxy) for ONE upload of the code (a zip), with the
   session's GPU key (OMU_GPU_API_KEY) and the zip's sha256. Only within OMU_BOOTSTRAP_WINDOW_S
   (15 minutes) of starting: if nothing valid arrives, it stops its own pod (runpodctl with
   RunPod's pod-scoped key), so a forgotten pod doesn't keep billing.
3. It unpacks the code to /workspace/omu-gpu and runs setup_pod.sh, then start.sh with
   ACESTEP_ONLY=1 (ACE-Step downloads and loads its models). Progress: GET /bootstrap/status.
4. It closes port 8000 and runs start.sh again: ACE-Step is reused, and omu-gpu takes port 8000.
5. It keeps running (the container stops when its first program ends).

If setup, ACE-Step or the hand-over fails, omu-gpu (and its watchdog) never runs, so nothing on the
pod would stop it: after OMU_BOOTSTRAP_FAIL_GRACE_S (10 minutes, so the server can still read why
from /bootstrap/status) it stops its own pod the same way. A stopped pod bills only its disk; the
server's guard then terminates it (D-163).

No secret is ever printed: log lines have the key variables' values blanked out.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

MAX_ZIP_BYTES = 5 * 1024 * 1024
KEY_VARS = ("RUNPOD_API_KEY", "OMU_GPU_API_KEY", "ACESTEP_API_KEY")
# The same v2 stop as omu_gpu.config.API_STOP_SNIPPET (a test keeps them equal): this file runs
# before OMU's code is on the pod, so it can't import it (D-147).
API_STOP_SNIPPET = """import json, os, urllib.request
base = os.environ.get('OMU_RUNPOD_API', 'https://api.runpod.io/v2')
req = urllib.request.Request(
    base + '/pods/' + os.environ['RUNPOD_POD_ID'] + '/action',
    data=json.dumps({'action': 'stop'}).encode(),
    method='POST',
    headers={'Authorization': 'Bearer ' + os.environ['RUNPOD_API_KEY'],
             'Content-Type': 'application/json'},
)
urllib.request.urlopen(req, timeout=30).read()
print('stopped through the REST API v2')
"""
STOP_COMMANDS = (
    ["python3", "-c", API_STOP_SNIPPET],
    ["runpodctl", "stop", "pod", "$RUNPOD_POD_ID"],
    ["runpodctl", "pod", "stop", "$RUNPOD_POD_ID"],
)


def redact(text: str) -> str:
    for name in KEY_VARS:
        value = os.environ.get(name)
        if value and len(value) >= 8:
            text = text.replace(value, "[redacted]")
    return text


class Bootstrap:
    """The receiver's state. Commands are argument lists, replaceable in tests."""

    def __init__(
        self,
        key: str,
        ws: Path,
        window_s: float,
        setup: list[str],
        start: list[str],
        template_start: list[str] | None,
        stop_commands: tuple[list[str], ...] = STOP_COMMANDS,
        clock: Any = time.monotonic,
        fail_grace_s: float = 600.0,
    ) -> None:
        self.key = key
        self.ws = ws
        self.window_s = window_s
        self.setup, self.start, self.template_start = setup, start, template_start
        self.stop_commands = stop_commands
        self.clock = clock
        self.began = clock()
        self.fail_grace_s = fail_grace_s
        self.failed_at: float | None = None
        self.failed_step: str | None = None  # "setup" or "start": whose log explains it
        self.phase = "waiting"  # waiting | setup | acestep | handover | done | failed | expired
        self.detail = ""
        self.exit_code: int | None = None
        self.received = False
        self.lock = threading.Lock()
        self.handed_over = threading.Event()

    # --- what the server sees -----------------------------------------------------------------

    def log_path(self, name: str) -> Path:
        return self.ws / "logs" / f"{name}.log"

    def status(self) -> dict[str, Any]:
        name = {"setup": "setup", "acestep": "start", "handover": "start"}.get(self.phase)
        if self.phase == "failed":  # the step that failed: its log is the reason (S1, 2026-12-12)
            name = self.failed_step
        tail = _tail([self.log_path(name)], lines=TAIL_LINES) if name else []
        return {
            "phase": self.phase,
            "detail": redact(self.detail),
            "exit_code": self.exit_code,
            "models_gb": round(_size(self.ws / "models") / 1024**3, 2),
            # ACE-Step's own folder (D-166): its server saves there, not in ws/models.
            "acestep_gb": round(_size(self.ws / ACESTEP_CHECKPOINTS) / 1e9, 2),
            "newest": _newest(self.ws / ACESTEP_CHECKPOINTS),
            "acestep_log_bytes": sum(_bytes(self.log_path(n)) for n in ACESTEP_LOGS),
            "acestep_tail": _tail([self.log_path(n) for n in ACESTEP_LOGS]),
            "window_left_s": max(0, int(self.window_s - (self.clock() - self.began)))
            if not self.received
            else None,
            "log_tail": tail,
        }

    def authorised(self, header: str | None) -> bool:
        given = (header or "").removeprefix("Bearer ").strip()
        return bool(given) and hmac.compare_digest(given.encode(), self.key.encode())

    # --- the upload ---------------------------------------------------------------------------

    def receive(self, body: bytes, sha256: str) -> tuple[int, str]:
        """Check and unpack the code. Returns (HTTP status, message)."""
        with self.lock:
            if self.received:
                return 409, "the code was already received; the window is closed"
            if self.clock() - self.began >= self.window_s:
                return 410, "the upload window has closed"
            if hashlib.sha256(body).hexdigest() != sha256.lower():
                return 400, "checksum mismatch"
            target = self.ws / "omu-gpu"
            try:
                with zipfile.ZipFile(io.BytesIO(body)) as z:
                    for member in z.namelist():  # nothing may land outside the target
                        resolved = (target / member).resolve()
                        if target.resolve() not in (resolved, *resolved.parents):
                            return 400, f"unsafe path in the zip: {member}"
                    if target.exists():
                        shutil.rmtree(target)
                    target.mkdir(parents=True)
                    z.extractall(target)
            except zipfile.BadZipFile:
                return 400, "not a zip file"
            self.received = True
            self.phase = "setup"
            threading.Thread(target=self.pipeline, daemon=True).start()
            return 200, "received; setup started"

    # --- after the upload ---------------------------------------------------------------------

    def _run(self, name: str, cmd: list[str], extra_env: dict[str, str] | None = None) -> int:
        self.log_path(name).parent.mkdir(parents=True, exist_ok=True)
        with self.log_path(name).open("w") as log:
            proc = subprocess.run(  # noqa: S603 (fixed commands from this file or the tests)
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=os.environ | (extra_env or {}),
                check=False,
            )
        return proc.returncode

    def pipeline(self) -> None:
        code = self._run("setup", self.setup)
        if code != 0:
            self.fail(code, "setup failed", "setup")
            return
        self.phase = "acestep"
        code = self._run("start", self.start, {"ACESTEP_ONLY": "1"})
        if code != 0:
            self.fail(code, "ACE-Step did not start", "start")
            return
        self.phase = "handover"
        self.handed_over.set()  # the server loop closes port 8000; main() runs start.sh again

    def fail(self, code: int, detail: str, step: str | None = None) -> None:
        self.phase, self.exit_code, self.detail = "failed", code, detail
        self.failed_step = step
        self.failed_at = self.clock()

    def failure_due(self) -> bool:
        """Failed long enough ago that the pod should stop itself."""
        return self.failed_at is not None and self.clock() - self.failed_at >= self.fail_grace_s

    def expire(self) -> str:
        """No valid upload in time: stop this pod so it doesn't keep billing."""
        self.phase = "expired"
        return self.stop_pod("no upload in time")

    def stop_pod(self, why: str) -> str:
        """Try each stop command until one works; the detail says which, or why none did."""
        results = []
        for template in self.stop_commands:
            cmd = [os.path.expandvars(part) for part in template]
            try:
                done = subprocess.run(  # noqa: S603
                    cmd, capture_output=True, text=True, timeout=60, check=False
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                results.append(f"{' '.join(template)}: {type(exc).__name__}")
                continue
            if done.returncode == 0:
                self.detail = f"{why}; stopped the pod ({' '.join(template)})"
                return self.detail
            results.append(f"{' '.join(template)}: exit {done.returncode}")
        self.detail = redact(f"{why}; stopping the pod failed: " + "; ".join(results))
        return self.detail


# Where ACE-Step's server saves its models at the pinned commit: <checkout>/checkpoints
# (acestep/api/startup_model_init.py); it doesn't read ACESTEP_CHECKPOINTS_DIR there (D-166).
ACESTEP_CHECKPOINTS = Path("ACE-Step-1.5") / "checkpoints"
TAIL_LINES = 20  # a failure shows this many of the failed step's last lines, keys blanked
ACESTEP_LOGS = ("acestep-download", "acestep")  # fetch_models.py's log, then ACE-Step's own
_PARTIAL = re.compile(r"(\.[0-9a-f]{8,})?\.incomplete$")
_HF_DOWNLOAD = Path(".cache") / "huggingface" / "download"


def _bytes(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _newest(root: Path) -> dict[str, Any] | None:
    """The file written last (the one downloading now), by its real name."""
    files = [f for f in root.rglob("*") if f.is_file()] if root.exists() else []
    if not files:
        return None
    f = max(files, key=lambda p: p.stat().st_mtime)
    rel = f.relative_to(root)
    partial = f.name.endswith(".incomplete")
    if rel.parts[:3] == _HF_DOWNLOAD.parts:
        rel = Path(*rel.parts[3:])
    name = _PARTIAL.sub("", rel.as_posix())
    return {"name": name, "gb": round(f.stat().st_size / 1e9, 2), "partial": partial}


def _tail(paths: list[Path], lines: int = 5) -> list[str]:
    """The last lines of the log written last; progress bars rewrite a line with \r."""
    live = [p for p in paths if p.exists()]
    if not live:
        return []
    path = max(live, key=lambda p: p.stat().st_mtime)
    with path.open("rb") as f:
        f.seek(max(0, path.stat().st_size - 8192))
        text = f.read().decode(errors="replace")
    parts = [x for x in re.split(r"[\r\n]+", text) if x.strip()]
    return [redact(x)[-200:] for x in parts[-lines:]]


def _size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def make_handler(boot: Bootstrap) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:  # no request logging (no URLs, no headers)
            pass

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"ok": True, "bootstrap": True})
            elif self.path == "/bootstrap/status":
                if not boot.authorised(self.headers.get("Authorization")):
                    self._send(401, {"detail": "missing or wrong key"})
                else:
                    self._send(200, boot.status())
            else:
                self._send(404, {"detail": "not found"})

        def _drain(self) -> None:
            """Read an upload we refuse, up to the size limit, before answering. Closing a
            connection with unread data makes Windows (and sometimes Linux) send a reset, which
            can abort the client while it reads our answer (the flaky test of 2026-12-06)."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return
            if 0 < length <= MAX_ZIP_BYTES:
                self.rfile.read(length)

        def do_PUT(self) -> None:
            if self.path != "/bootstrap/code":
                self._drain()
                self._send(404, {"detail": "not found"})
                return
            if not boot.authorised(self.headers.get("Authorization")):
                self._drain()
                self._send(401, {"detail": "missing or wrong key"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send(400, {"detail": "a numeric Content-Length is needed"})
                return
            if length <= 0 or length > MAX_ZIP_BYTES:
                self._send(413, {"detail": f"the code must be 1 byte to {MAX_ZIP_BYTES} bytes"})
                return
            code, message = boot.receive(self.rfile.read(length), self.headers.get("X-Sha256", ""))
            self._send(code, {"detail": message})

    return Handler


def serve(boot: Bootstrap, port: int, poll_s: float = 1.0) -> ThreadingHTTPServer:
    """Serve until the hand-over or the window's end. Returns the closed server."""
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(boot))  # noqa: S104 (the proxy)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
    ).start()
    while True:
        if boot.handed_over.wait(poll_s):
            break
        if boot.phase == "failed":
            if boot.failure_due():  # the server had its grace to read why
                print(boot.stop_pod(boot.detail), flush=True)
                break
            continue  # keep answering /bootstrap/status so the server sees why
        if not boot.received and boot.clock() - boot.began >= boot.window_s:
            print(boot.expire(), flush=True)
            break
    server.shutdown()
    server.server_close()
    return server


def main() -> int:
    key = os.environ.get("OMU_GPU_API_KEY", "")
    if len(key) < 32:
        print("OMU_GPU_API_KEY missing or shorter than 32 characters", flush=True)
        return 1
    ws = Path(os.environ.get("OMU_WS", "/workspace"))
    (ws / "logs").mkdir(parents=True, exist_ok=True)
    here = ws / "omu-gpu"
    template = os.environ.get("OMU_TEMPLATE_START", "/start.sh")
    boot = Bootstrap(
        key=key,
        ws=ws,
        window_s=float(os.environ.get("OMU_BOOTSTRAP_WINDOW_S", "900")),
        fail_grace_s=float(os.environ.get("OMU_BOOTSTRAP_FAIL_GRACE_S", "600")),
        setup=["bash", str(here / "setup_pod.sh")],
        start=["bash", str(here / "start.sh")],
        template_start=["bash", template] if Path(template).is_file() else None,
    )
    if boot.template_start:  # nginx and the web terminal, as the image would start them
        log = (ws / "logs" / "template.log").open("w")
        subprocess.Popen(boot.template_start, stdin=subprocess.DEVNULL, stdout=log, stderr=log)  # noqa: S603
    print("omu bootstrap: waiting for the code on :8000", flush=True)
    serve(boot, int(os.environ.get("OMU_BOOTSTRAP_PORT", "8000")))
    if boot.phase == "handover":
        code = boot._run("start", boot.start)  # ACE-Step is reused; omu-gpu takes port 8000
        print(f"omu bootstrap: start.sh finished with exit code {code}", flush=True)
        if code == 0:
            boot.phase = "done"
        else:  # port 8000 is closed now, so nobody reads the status: wait, then stop
            boot.fail(code, "omu-gpu did not start")
            time.sleep(boot.fail_grace_s)
            print(boot.stop_pod(boot.detail), flush=True)
    else:
        print(f"omu bootstrap: {boot.phase}: {redact(boot.detail)}", flush=True)
    while True:  # the container lives as long as this first program
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main())
