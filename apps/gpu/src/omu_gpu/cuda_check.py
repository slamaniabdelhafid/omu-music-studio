"""GPU self-check with a real kernel execution, not torch.cuda.is_available() (a project rule).

A 4096x4096 matmul runs on the GPU; a 256x256 slice is recomputed on the CPU and compared.
Device detection alone can succeed on a build that can't execute kernels on the card, so
only a computed, matching result counts. The service refuses to report healthy without it.
NOT VERIFIED until it runs on a real GPU.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class CudaCheck:
    ok: bool
    device: str | None = None
    vram_gb: float | None = None
    capability: str | None = None
    matmul_ms: float | None = None
    max_abs_error: float | None = None
    error: str | None = None

    def public(self) -> dict[str, Any]:
        return asdict(self)


def run_cuda_check(size: int = 4096) -> CudaCheck:
    try:
        import torch
    except ImportError:
        return CudaCheck(ok=False, error="torch is not installed (CPU-only install)")
    try:
        if not torch.cuda.is_available():
            return CudaCheck(ok=False, error="no CUDA device visible")
        props = torch.cuda.get_device_properties(0)
        gen = torch.Generator().manual_seed(0)
        a = torch.randn(size, size, generator=gen)
        b = torch.randn(size, size, generator=gen)
        a_gpu, b_gpu = a.cuda(), b.cuda()
        torch.cuda.synchronize()
        started = time.perf_counter()
        c_gpu = a_gpu @ b_gpu
        torch.cuda.synchronize()  # the kernel really ran
        ms = (time.perf_counter() - started) * 1000
        k = 256
        expected = a[:k] @ b[:, :k]
        err = float((c_gpu[:k, :k].cpu() - expected).abs().max())
        # TF32 may be used for float32 matmuls on Ampere+ GPUs; allow for it.
        ok = err < 0.5 and bool(torch.isfinite(c_gpu).all())
        return CudaCheck(
            ok=ok,
            device=props.name,
            vram_gb=round(props.total_memory / 1024**3, 1),
            capability=f"{props.major}.{props.minor}",
            matmul_ms=round(ms, 2),
            max_abs_error=round(err, 5),
            error=None if ok else "the GPU result did not match the CPU result",
        )
    except Exception as exc:
        return CudaCheck(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
