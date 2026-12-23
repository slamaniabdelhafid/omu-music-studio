"""GPU_GUARD_ENABLED (D-067): only the server's worker guards the pod; true when unset."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from omu.config import Settings
from omu.services import gpu_control
from omu.services.preflight import preflight
from omu.worker import main as worker_main


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_secret_key": "x" * 40,
        "runpod_api_key": SecretStr("rp-test-key"),
        "runpod_pod_id": "pod123",
    }
    return Settings(_env_file=None, **(base | kw))  # type: ignore[call-arg]


def names(jobs: list[Any]) -> set[str]:
    return {j.name for j in jobs}


def test_unset_means_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GPU_GUARD_ENABLED", raising=False)
    assert Settings(_env_file=None).gpu_guard_enabled is True  # type: ignore[call-arg]
    monkeypatch.setenv("GPU_GUARD_ENABLED", "false")
    assert Settings(_env_file=None).gpu_guard_enabled is False  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("enabled", "key", "pod", "scheduled"),
    [
        (True, "rp-test-key", "pod123", True),
        (False, "rp-test-key", "pod123", False),  # the PC: never touches the pod
        (True, "", "pod123", False),  # nothing to guard with
        (True, "rp-test-key", "", False),
    ],
)
def test_the_guard_is_scheduled_only_where_enabled_and_configured(
    enabled: bool, key: str, pod: str, scheduled: bool
) -> None:
    st = settings(gpu_guard_enabled=enabled, runpod_api_key=SecretStr(key), runpod_pod_id=pod)
    assert st.gpu_guard_scheduled is scheduled
    jobs = names(worker_main.cron_jobs(st))
    assert ("cron:gpu_guard" in jobs) is scheduled
    assert "cron:sweep" in jobs  # the sweep runs everywhere


def test_a_disabled_guard_does_nothing_even_if_called(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_runpod(*_a: Any, **_k: Any) -> None:
        raise AssertionError("RunPod must not be contacted")

    monkeypatch.setattr("omu.providers.runpod.RunPodClient", no_runpod)
    ctx: dict[str, Any] = {"settings": settings(gpu_guard_enabled=False)}
    assert asyncio.run(worker_main.gpu_guard(ctx)) == "disabled: GPU_GUARD_ENABLED=false"
    assert "gpu_guard_backoff" not in ctx


def test_start_refuses_where_nothing_would_stop_the_pod() -> None:
    class NoRunPod:
        async def pod(self, _pod_id: str) -> None:
            raise AssertionError("RunPod must not be contacted")

    out = asyncio.run(
        gpu_control.start(
            None,  # type: ignore[arg-type]
            settings(gpu_guard_enabled=False),
            NoRunPod(),  # type: ignore[arg-type]
            lambda _q: True,
        )
    )
    assert out.code == 1 and "GPU_GUARD_ENABLED=false" in out.lines[0]


@pytest.mark.parametrize("enabled", [True, False])
def test_preflight_names_the_setting(tmp_path: Path, enabled: bool) -> None:
    env = tmp_path / ".env"
    env.write_text("A=1\n")
    r = preflight(
        settings(gpu_guard_enabled=enabled, local_storage_dir=tmp_path, gpu_spool_dir=tmp_path),
        env,
        ram_gb=4.0,
        runpodctl=("/usr/local/bin/runpodctl", "3.0.1"),
    )
    if enabled:
        assert any(x.startswith("GPU_GUARD_ENABLED: this machine's worker") for x in r.ok)
    else:
        assert any(x.startswith("GPU_GUARD_ENABLED=false") for x in r.fail)
