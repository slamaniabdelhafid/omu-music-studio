"""Memory footprint (D-061): one OpenBLAS thread by default, heavy providers built on first
use, and one worker job at a time. Import checks run in fresh subprocesses."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading

from omu.providers.lazy import Lazy


def run(code: str, env: dict[str, str] | None = None) -> dict[str, object]:
    full_env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    full_env.update(env or {})
    out = subprocess.run(  # noqa: S603 (our own test code, not untrusted input)
        [sys.executable, "-c", code], capture_output=True, text=True, env=full_env, check=True
    )
    result: dict[str, object] = json.loads(out.stdout.strip().splitlines()[-1])
    return result


def test_openblas_runs_one_thread_unless_the_environment_says_otherwise() -> None:
    code = "import json, os, omu; print(json.dumps({'t': os.environ['OPENBLAS_NUM_THREADS']}))"
    assert run(code) == {"t": "1"}
    assert run(code, {"OPENBLAS_NUM_THREADS": "4"}) == {"t": "4"}


HEAVY = ["scipy", "pedalboard", "librosa", "numba", "qdrant_client", "fastembed"]

BUILD = """
import json, sys
from pydantic import SecretStr
from omu.config import Settings
from omu.providers.registry import build_providers
s = Settings(_env_file=None, app_secret_key="x" * 40, audio_dsp_provider="native",
             embeddings_provider="local", vector_provider="qdrant")
p = build_providers(s)
before = {m: m in sys.modules for m in %(heavy)r}
%(use)s
after = {m: m in sys.modules for m in %(heavy)r}
print(json.dumps({"before": before, "after": after}))
"""


def test_building_providers_loads_no_heavy_library() -> None:
    """What the API does at startup: nothing heavy gets imported."""
    result = run(BUILD % {"heavy": HEAVY, "use": "pass"})
    assert result["before"] == dict.fromkeys(HEAVY, False)


def test_the_first_use_builds_the_provider_in_that_process() -> None:
    use = """
import asyncio, io, wave
buf = io.BytesIO()
with wave.open(buf, "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(b"\\0\\0" * 22050)
asyncio.run(p.analyzer.analyze(buf.getvalue()))
"""
    result = run(BUILD % {"heavy": HEAVY, "use": use})
    after = result["after"]
    assert isinstance(after, dict)
    assert after["scipy"] and after["pedalboard"]  # the analyzer's libraries, now loaded
    assert not after["qdrant_client"] and not after["fastembed"]  # still untouched


def test_lazy_builds_once_even_under_concurrent_first_use() -> None:
    built: list[int] = []

    class Thing:
        def __init__(self) -> None:
            built.append(1)
            self.value = 42

    lazy = Lazy("thing", Thing)
    assert "not built yet" in repr(lazy) and not lazy.built
    threads = [threading.Thread(target=lambda: lazy.value) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert built == [1] and lazy.value == 42 and lazy.built


def test_the_worker_runs_one_song_at_a_time_by_default() -> None:
    from omu.config import Settings

    assert Settings(_env_file=None, app_secret_key="x" * 40).worker_max_jobs == 1  # type: ignore[call-arg]
