"""The pod stops itself through RunPod's REST API v2 (D-147), before falling back to runpodctl.

REST v1 is retired (2026-11-15), and runpodctl up to 3.0.x calls it (runpodctl's
internal/api/client.go: DefaultBaseURL https://rest.runpod.io/v1 at v3.0.1; v3.1.1, 2026-11-12,
moved to https://api.runpod.io/v2). Which runpodctl a pod image ships isn't up to OMU, so the
watchdog and the bootstrap receiver first call v2 themselves, with the pod-scoped RUNPOD_API_KEY
RunPod puts on every pod. Tested here against a local HTTP server standing in for RunPod."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest

from omu_gpu.config import API_STOP_SNIPPET, Settings
from tests.test_bootstrap import bootstrap

KEY = "pod-scoped-key-" + "z" * 20


class Recorder(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[dict[str, Any]]] = []
    status = 200

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", 0))
        Recorder.seen.append(
            {
                "path": self.path,
                "auth": self.headers.get("authorization"),
                "body": json.loads(self.rfile.read(length) or b"{}"),
            }
        )
        self.send_response(Recorder.status)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"id": "pod9abcd1", "status": "EXITED"}')

    def log_message(self, *_args: Any) -> None:
        return


@pytest.fixture
def runpod() -> Iterator[str]:
    Recorder.seen, Recorder.status = [], 200
    server = http.server.HTTPServer(("127.0.0.1", 0), Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v2"
    server.shutdown()


def run_snippet(base: str) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"RUNPOD_POD_ID": "pod9abcd1", "RUNPOD_API_KEY": KEY, "OMU_RUNPOD_API": base}
    return subprocess.run(  # noqa: S603 (our own snippet, no shell)
        [sys.executable, "-c", API_STOP_SNIPPET],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_the_snippet_stops_the_pod_through_v2(runpod: str) -> None:
    done = run_snippet(runpod)
    assert done.returncode == 0, done.stderr
    assert Recorder.seen == [
        {"path": "/v2/pods/pod9abcd1/action", "auth": f"Bearer {KEY}", "body": {"action": "stop"}}
    ]


def test_a_refusal_fails_without_showing_the_key(runpod: str) -> None:
    Recorder.status = 403
    done = run_snippet(runpod)
    assert done.returncode != 0
    assert KEY not in done.stdout + done.stderr


def test_v2_comes_first_in_the_watchdog_and_the_bootstrap_receiver() -> None:
    first = Settings(api_key="k" * 40).stop_commands[0]
    assert first == ("python3", "-c", API_STOP_SNIPPET)
    assert list(bootstrap.STOP_COMMANDS[0]) == ["python3", "-c", API_STOP_SNIPPET]
    # runpodctl stays as the fallback, both forms (D-074).
    rest = [tuple(c) for c in Settings(api_key="k" * 40).stop_commands[1:]]
    assert ("runpodctl", "stop", "pod", "$RUNPOD_POD_ID") in rest
    assert ("runpodctl", "pod", "stop", "$RUNPOD_POD_ID") in rest
