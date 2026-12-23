"""Jobs: one GPU job at a time, queued, idempotent, cancellable, metered (D-058).

A job's outputs live in its own temp folder until the PC deletes the job after verifying its
copy, or until the TTL sweep (owner-approved automatic deletion of the GPU host's temporary
copies only). GPU seconds are the wall time a job held the GPU.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

KINDS = (
    "generate",
    "separate",
    "transcribe",
    "separate_vocals",
    "convert_voice",
    "train_voice",
    "setup_voice",
)
# Inputs deleted from the pod as soon as their job ends, whatever the outcome: the owner's voice
# model and recordings are never kept there (owner's rule 2026-12-09, D-161).
EPHEMERAL_ROLES = ("model", "dataset", "target")


@dataclass
class Output:
    name: str
    bytes: int
    sha256: str
    content_type: str
    duration_s: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Job:
    id: str
    kind: str
    params: dict[str, Any]
    inputs: dict[str, str]  # role -> blob sha256
    idempotency_key: str
    status: str = "queued"  # queued | running | succeeded | failed | cancelled
    error: str | None = None
    gpu_seconds: float = 0.0
    outputs: list[Output] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    cancel: asyncio.Event = field(default_factory=asyncio.Event)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "error": self.error,
            "gpu_seconds": round(self.gpu_seconds, 2),
            "outputs": [o.__dict__ for o in self.outputs],
        }


class Backend(Protocol):
    async def run(
        self, job: Job, inputs: dict[str, Path], out_dir: Path, cancel: asyncio.Event
    ) -> list[Path]:
        """Do the work; return the output files written into `out_dir`."""
        ...


class QueueFull(RuntimeError):
    pass


def describe(path: Path) -> Output:
    import soundfile as sf

    data = path.read_bytes()
    content_type = {".flac": "audio/flac", ".wav": "audio/wav", ".json": "application/json"}.get(
        path.suffix, "application/octet-stream"
    )
    duration = None
    if content_type.startswith("audio/"):
        info = sf.info(str(path))
        duration = round(info.frames / info.samplerate, 3)
    return Output(path.name, len(data), hashlib.sha256(data).hexdigest(), content_type, duration)


class JobManager:
    def __init__(self, work_dir: Path, backend: Backend, blob_path: Any, queue_max: int) -> None:
        self.dir = work_dir / "jobs"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.backend = backend
        self._blob_path = blob_path
        self.jobs: dict[str, Job] = {}
        self._by_key: dict[str, str] = {}
        self._queue: asyncio.Queue[Job] = asyncio.Queue()
        self._queue_max = queue_max
        self.last_activity = time.monotonic()
        self._worker: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._worker = asyncio.create_task(self._run_forever())

    async def stop(self) -> None:
        if self._worker:
            self._worker.cancel()

    @property
    def busy(self) -> bool:
        return any(j.status in ("queued", "running") for j in self.jobs.values())

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def submit(
        self, kind: str, params: dict[str, Any], inputs: dict[str, str], key: str
    ) -> tuple[Job, bool]:
        """Returns (job, created). A repeated idempotency key returns the existing job."""
        self.touch()
        if key in self._by_key and self._by_key[key] in self.jobs:
            return self.jobs[self._by_key[key]], False
        if sum(1 for j in self.jobs.values() if j.status == "queued") >= self._queue_max:
            raise QueueFull("the GPU queue is full; retry shortly")
        job = Job(uuid.uuid4().hex, kind, params, inputs, key)
        self.jobs[job.id] = job
        self._by_key[key] = job.id
        self._queue.put_nowait(job)
        return job, True

    def out_dir(self, job: Job) -> Path:
        return self.dir / job.id

    async def _run_forever(self) -> None:
        while True:
            job = await self._queue.get()
            if job.status != "queued":
                continue  # cancelled while waiting
            await self._run(job)

    async def _run(self, job: Job) -> None:
        job.status = "running"
        self.touch()
        out = self.out_dir(job)
        out.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        try:
            inputs = {role: self._blob_path(sha) for role, sha in job.inputs.items()}
            missing = [role for role, p in inputs.items() if not p.is_file()]
            if missing:
                raise FileNotFoundError(f"inputs not uploaded: {missing}")
            files = await self.backend.run(job, inputs, out, job.cancel)
            if job.cancel.is_set():
                job.status = "cancelled"
            else:
                job.outputs = [await asyncio.to_thread(describe, f) for f in files]
                job.status = "succeeded"
        except asyncio.CancelledError:
            job.status = "cancelled"
            raise
        except Exception as exc:
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"[:500]
        finally:
            self._drop_ephemeral(job)
            shutil.rmtree(out / "_private", ignore_errors=True)
            if job.status == "cancelled" or job.id not in self.jobs:
                shutil.rmtree(out, ignore_errors=True)  # cancelled or deleted: nobody fetches it
            job.gpu_seconds = time.monotonic() - started
            job.finished_at = time.time()
            self.touch()

    def cancel(self, job: Job) -> None:
        job.cancel.set()
        if job.status == "queued":  # it will never run, so its finally never comes
            job.status = "cancelled"
            job.finished_at = time.time()
            self._drop_ephemeral(job)
        elif job.finished_at is not None:
            # The client gave up after the job ended (its timeout passed while it fetched):
            # nobody downloads these outputs (a converted vocal, a trained model) any more.
            shutil.rmtree(self.out_dir(job), ignore_errors=True)
            job.outputs = []

    def live_inputs(self) -> frozenset[str]:
        """The uploads a queued or running job still needs (the blob sweep keeps them)."""
        return frozenset(
            sha
            for j in self.jobs.values()
            if j.status in ("queued", "running")
            for sha in j.inputs.values()
        )

    def _in_use(self, sha: str, but: Job | None = None) -> bool:
        return any(
            j is not but and j.status in ("queued", "running") and sha in j.inputs.values()
            for j in self.jobs.values()
        )

    def _drop_ephemeral(self, job: Job) -> None:
        """The owner's voice (model, recordings, target) never stays on the pod after its job.
        A blob another live job still needs (the same model, same sha256) waits for that one."""
        for role in EPHEMERAL_ROLES:
            if role in job.inputs and not self._in_use(job.inputs[role], but=job):
                self._blob_path(job.inputs[role]).unlink(missing_ok=True)

    def drop_unclaimed(self, inputs: dict[str, str]) -> None:
        """A refused or duplicate submission's uploads: the owner's voice goes (also a part
        still incomplete) unless a live job uses it. A malformed id names no file: skipped."""
        for role, sha in inputs.items():
            if role not in EPHEMERAL_ROLES or self._in_use(sha):
                continue
            try:
                done = self._blob_path(sha)
            except Exception:  # noqa: S112 - a bad sha256 can't name a file to remove
                continue
            done.unlink(missing_ok=True)
            done.with_suffix(".part").unlink(missing_ok=True)

    def delete(self, job: Job) -> None:
        """The PC has its verified copy: remove the job's temp files and forget it."""
        self.cancel(job)
        shutil.rmtree(self.out_dir(job), ignore_errors=True)
        self.jobs.pop(job.id, None)
        self._by_key.pop(job.idempotency_key, None)

    def sweep(self, older_than_s: float) -> int:
        """Drop finished jobs (and their files) older than the TTL. Returns how many."""
        cutoff = time.time() - older_than_s
        old = [
            j for j in self.jobs.values() if j.finished_at is not None and j.finished_at < cutoff
        ]
        for j in old:
            self.delete(j)
        # Folders no job knows about (from a crash or restart) go too.
        for d in self.dir.iterdir():
            if d.is_dir() and d.name not in self.jobs and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        return len(old)

    def temp_bytes(self) -> int:
        return sum(f.stat().st_size for f in self.dir.rglob("*") if f.is_file())
