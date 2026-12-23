"""omu-gpu: the only thing reachable from outside the GPU pod (D-058).

Exposed through RunPod's HTTPS proxy. Every route except GET /health needs the API key.
Requests are kept short (RunPod's proxy cuts at 100 s): uploads and downloads go in chunks,
jobs are submitted and then polled.

    GET    /health                          "ok" only (no key, no details)
    GET    /v1/status                       GPU check, models, queue, temp use, idle countdown
    HEAD   /v1/blobs/{sha256}               how much of an upload arrived (Upload-Offset)
    PUT    /v1/blobs/{sha256}               one chunk, with Content-Range: bytes a-b/total
    POST   /v1/jobs                         submit {kind, params, inputs, idempotency_key}
    GET    /v1/jobs/{id}                    status, error, GPU seconds, outputs manifest
    GET    /v1/jobs/{id}/outputs/{name}     an output file; Range requests supported
    POST   /v1/jobs/{id}/cancel             stop a queued or running job
    DELETE /v1/jobs/{id}                    the PC has verified its copy: delete temp files
    GET    /v1/temp                         temp bytes on the host (for the orphan report)
"""

from __future__ import annotations

import asyncio
import re
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from omu_gpu import voice
from omu_gpu.auth import KeyGuard
from omu_gpu.backends import GpuBackend, StubBackend
from omu_gpu.blobs import BlobError, BlobStore
from omu_gpu.config import Settings
from omu_gpu.cuda_check import CudaCheck, run_cuda_check
from omu_gpu.jobs import KINDS, Backend, Job, JobManager, QueueFull
from omu_gpu.watchdog import Runner, Watchdog, run_command

RANGE = re.compile(r"^bytes=(\d+)-(\d*)$")
CONTENT_RANGE = re.compile(r"^bytes (\d+)-(\d+)/(\d+)$")
JOB_ID = re.compile(r"^[0-9a-f]{32}$")
# Reads that report on the service without using the GPU: they don't reset the idle timer.
READ_ONLY = {("GET", "/v1/status"), ("GET", "/v1/temp")}


class JobIn(BaseModel):
    kind: str
    params: dict[str, Any] = Field(default_factory=dict)
    inputs: dict[str, str] = Field(default_factory=dict, max_length=3)
    idempotency_key: str = Field(min_length=8, max_length=128)


def create_app(
    settings: Settings,
    *,
    backend: Backend | None = None,
    runner: Runner = run_command,
    background: bool = True,
) -> FastAPI:
    # A fresh start: anything left in the work folder is from a previous session.
    shutil.rmtree(settings.work_dir, ignore_errors=True)
    voice.remove_leftovers(settings.tools_dir)  # a crash mid-training left the owner's voice
    blobs = BlobStore(
        settings.work_dir / "blobs", settings.max_blob_bytes, settings.max_model_bytes
    )
    if backend is None:
        backend = StubBackend() if settings.backend == "stub" else GpuBackend(settings)
    jobs = JobManager(settings.work_dir, backend, blobs.path, settings.queue_max)
    watchdog = Watchdog(
        jobs,
        blobs,
        idle_stop_minutes=settings.idle_stop_minutes,
        max_session_minutes=settings.max_session_minutes,
        stop_commands=settings.stop_commands,
        job_ttl_s=settings.job_ttl_s,
        runner=runner,
    )
    guard = KeyGuard(settings.api_key, settings.failed_auth_limit, settings.lockout_s)
    state: dict[str, Any] = {"cuda": None}

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        jobs.start()
        tasks = []
        if background:
            tasks.append(asyncio.create_task(watchdog.run_forever()))
        if settings.backend == "stub":
            state["cuda"] = CudaCheck(ok=False, error="stub backend (no GPU work)")
        else:
            state["cuda"] = await asyncio.to_thread(run_cuda_check)
        yield
        for t in tasks:
            t.cancel()
        await jobs.stop()

    app = FastAPI(
        title="omu-gpu", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.jobs, app.state.watchdog, app.state.blobs = jobs, watchdog, blobs

    @app.middleware("http")
    async def require_key(request: Request, call_next: Any) -> Response:
        if request.url.path == "/health":
            passed: Response = await call_next(request)
            return passed
        client = request.client.host if request.client else "?"
        if guard.locked(client):
            return JSONResponse({"detail": "too many failed attempts"}, status_code=429)
        if not guard.check(client, request.headers.get("authorization")):
            return JSONResponse({"detail": "missing or wrong API key"}, status_code=401)
        # Only real work keeps the pod awake. The server's guard reads /v1/status every few
        # minutes; counting that as activity meant this watchdog could never fire (D-113, 5c).
        if (request.method, request.url.path) not in READ_ONLY:
            jobs.touch()
        allowed: Response = await call_next(request)
        return allowed

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    async def _acestep_loaded() -> dict[str, str | None]:
        """The model check (D-146): what ACE-Step reports it has loaded, not what we asked for."""
        loaded = getattr(backend, "loaded_models", None)
        if loaded is None:
            return {
                "loaded_model": None,
                "loaded_lm_model": None,
                "error": f"{settings.backend} backend",
            }
        try:
            return dict(await loaded())
        except Exception as exc:  # ACE-Step down or still loading: say so, never fail the status
            return {"loaded_model": None, "loaded_lm_model": None, "error": type(exc).__name__}

    @app.get("/v1/status")
    async def status() -> dict[str, Any]:
        cuda: CudaCheck | None = state["cuda"]
        return {
            "backend": settings.backend,
            "mode": settings.mode,
            "healthy": bool(cuda and cuda.ok) or settings.backend == "stub",
            "cuda_check": cuda.public() if cuda else None,
            "models": {
                "dit": settings.acestep_model,
                "lm": settings.acestep_lm_model,
                "demucs": settings.demucs_model,
                "whisper": settings.whisper_model,
            },
            "queue": {
                "queued": sum(1 for j in jobs.jobs.values() if j.status == "queued"),
                "running": sum(1 for j in jobs.jobs.values() if j.status == "running"),
            },
            "temp_bytes": jobs.temp_bytes(),
            "gpu_seconds_total": round(sum(j.gpu_seconds for j in jobs.jobs.values()), 2),
            "idle_stop_in_s": round(watchdog.seconds_until_idle_stop()),
            # Read by the server's guard (D-146): GPU work that isn't a song keeps the pod.
            "last_work_age_s": round(time.monotonic() - jobs.last_activity, 1),
            "acestep": await _acestep_loaded(),
            "stop_requested": watchdog.stop_requested,
            "stop_failed": watchdog.stop_failed,
        }

    @app.head("/v1/blobs/{sha}")
    async def blob_state(sha: str) -> Response:
        try:
            st = blobs.state(sha)
        except BlobError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        if st is None:
            return Response(status_code=404)
        return Response(
            headers={"Upload-Offset": str(st[0]), "Upload-Complete": str(st[1]).lower()}
        )

    @app.put("/v1/blobs/{sha}")
    async def blob_chunk(sha: str, request: Request) -> dict[str, Any]:
        m = CONTENT_RANGE.match(request.headers.get("content-range", ""))
        if not m:
            raise HTTPException(400, "Content-Range: bytes start-end/total is required")
        start, end, total = (int(x) for x in m.groups())
        if end - start + 1 > settings.chunk_bytes:
            raise HTTPException(413, f"chunks are at most {settings.chunk_bytes} bytes")
        data = await request.body()
        if len(data) != end - start + 1:
            raise HTTPException(400, "chunk length does not match Content-Range")
        try:
            have, done = await asyncio.to_thread(blobs.put_chunk, sha, start, data, total)
        except BlobError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return {"received": have, "complete": done}

    @app.post("/v1/jobs", status_code=202)
    async def submit(body: JobIn) -> dict[str, Any]:
        if body.kind not in KINDS:
            jobs.drop_unclaimed(body.inputs)
            raise HTTPException(400, f"kind must be one of {KINDS}")
        if body.kind == "generate" and settings.mode == "voice":  # D-203
            jobs.drop_unclaimed(body.inputs)
            raise HTTPException(409, "this pod runs in voice mode: ACE-Step is not started")
        if len(str(body.params)) > 64_000:
            jobs.drop_unclaimed(body.inputs)
            raise HTTPException(413, "params too large")
        try:
            voice.check_inputs(body.kind, body.params, set(body.inputs))
        except ValueError as exc:
            jobs.drop_unclaimed(body.inputs)
            raise HTTPException(400, str(exc)) from exc
        for role, sha in body.inputs.items():
            try:
                if blobs.state(sha) != (blobs.path(sha).stat().st_size, True):
                    jobs.drop_unclaimed(body.inputs)
                    raise HTTPException(409, f"input {role!r} is not fully uploaded")
            except (BlobError, FileNotFoundError) as exc:
                jobs.drop_unclaimed(body.inputs)
                raise HTTPException(409, f"input {role!r} is not uploaded") from exc
        try:
            job, created = jobs.submit(body.kind, body.params, body.inputs, body.idempotency_key)
        except QueueFull as exc:
            jobs.drop_unclaimed(body.inputs)
            raise HTTPException(429, str(exc)) from exc
        if not created:
            # A retry with the same key gets the earlier job; this upload of the owner's voice is
            # nobody's (kept only while a live job still uses the same file).
            jobs.drop_unclaimed(body.inputs)
        return job.public()

    def _job(job_id: str) -> Job:
        job = jobs.jobs.get(job_id) if JOB_ID.match(job_id) else None
        if job is None:
            raise HTTPException(404, "no such job")
        return job

    @app.get("/v1/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, Any]:
        return _job(job_id).public()

    @app.get("/v1/jobs/{job_id}/outputs/{name}")
    async def output(job_id: str, name: str, request: Request) -> Response:
        job = _job(job_id)
        if name not in {o.name for o in job.outputs}:  # never a path the client chose
            raise HTTPException(404, "no such output")
        path = jobs.out_dir(job) / name
        size = path.stat().st_size
        m = RANGE.match(request.headers.get("range", ""))
        if not m:
            return Response(path.read_bytes(), media_type="application/octet-stream")
        start = int(m.group(1))
        end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
        if start > end:
            raise HTTPException(416, "range not satisfiable")
        with path.open("rb") as f:
            f.seek(start)
            chunk = f.read(end - start + 1)
        return Response(
            chunk,
            status_code=206,
            media_type="application/octet-stream",
            headers={"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"},
        )

    @app.post("/v1/jobs/{job_id}/cancel")
    async def cancel(job_id: str) -> dict[str, Any]:
        job = _job(job_id)
        jobs.cancel(job)
        return job.public()

    @app.delete("/v1/jobs/{job_id}", status_code=204)
    async def delete(job_id: str) -> Response:
        jobs.delete(_job(job_id))
        return Response(status_code=204)

    @app.get("/v1/temp")
    async def temp() -> dict[str, int]:
        return {"job_bytes": jobs.temp_bytes(), "jobs": len(jobs.jobs)}

    return app


def from_env() -> FastAPI:
    """For `uvicorn --factory omu_gpu.app:from_env` (local runs on another port)."""
    return create_app(Settings.from_env())


def main() -> None:
    import uvicorn

    uvicorn.run(from_env(), host="0.0.0.0", port=8000, log_level="info")  # noqa: S104


if __name__ == "__main__":
    main()
