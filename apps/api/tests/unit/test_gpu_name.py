"""D-075: the GPU's real name when known: RunPod's, else the CUDA self-check's device."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from pydantic import SecretStr

from omu.config import Settings
from omu.providers.gpu import GpuUnavailable
from omu.providers.runpod import PodState
from omu.services.gpu_control import cuda_device, gpu_name

PASSED = {"cuda_check": {"ok": True, "device": "NVIDIA GeForce RTX 4090", "vram_gb": 24.0}}


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "app_secret_key": "x" * 40,
        "ace_step_base_url": "https://pod123-8000.proxy.runpod.net",
        "ace_step_api_key": SecretStr("k" * 40),
    }
    return Settings(_env_file=None, **(base | kw))  # type: ignore[call-arg]


def pod(status: str = "RUNNING", gpu: str | None = None) -> PodState:
    return PodState("pod123", status, 0.89, None, gpu)


def answer(value: Any) -> Any:
    calls: list[int] = []

    async def status() -> dict[str, Any]:
        calls.append(1)
        if isinstance(value, Exception):
            raise value
        return value  # type: ignore[no-any-return]

    status.calls = calls  # type: ignore[attr-defined]
    return status


def name(st: Settings, p: PodState, fn: Any) -> str | None:
    return asyncio.run(gpu_name(st, p, fn))


def test_the_cuda_checks_device_names_the_gpu_once_it_passed() -> None:
    assert name(settings(), pod(), answer(PASSED)) == "NVIDIA GeForce RTX 4090"
    assert cuda_device({"cuda_check": {"ok": False, "device": "x", "error": "no kernel"}}) is None
    assert cuda_device({"cuda_check": None}) is None
    assert cuda_device({}) is None


def test_runpods_name_wins_and_needs_no_call() -> None:
    fn = answer(PASSED)
    assert name(settings(), pod(gpu="RTX 4090 (RunPod)"), fn) == "RTX 4090 (RunPod)"
    assert fn.calls == []


def test_unknown_while_stopped_unreachable_or_not_configured() -> None:
    fn = answer(PASSED)
    assert name(settings(), pod("EXITED"), fn) is None and fn.calls == []  # no call when stopped
    assert name(settings(), pod(), answer(GpuUnavailable("not up yet"))) is None
    assert name(settings(), pod(), answer(httpx.ConnectError("refused"))) is None
    fn = answer(PASSED)
    assert name(settings(ace_step_base_url=""), pod(), fn) is None and fn.calls == []
