"""The PC's side of the rented GPU (D-058): one client for the omu-gpu service, and the
providers built on it: ACE-Step generation, Demucs separation, faster-whisper transcription.

No storage bucket: audio travels with the requests. Every exchange is short because RunPod's
proxy cuts requests at 100 s:
- inputs go up in 8 MiB chunks, addressed by sha256, resumed from where they stopped;
- a job is submitted (idempotent per take), then polled;
- outputs come down in 8 MiB ranges, resumed, and checked against the host's sha256;
- each output is then written to the PC's disk under a temporary name, fsynced, read back and
  re-hashed FROM DISK, and only then renamed into place in the spool folder. A mismatch
  downloads it again (the host copy still exists); a failed or interrupted write raises and
  leaves the host copy alone;
- only when every output of the job is on disk and verified is the job deleted on the host
  (the owner's rule, D-060 item 12, reversed from an earlier in-memory check). The host's own
  2 h sweep of old temp folders stays as the backstop.
A process sends at most `max_in_flight` jobs at a time (the GPU runs one), so worker jobs x
takes per run queue instead of piling onto one GPU. A cancelled caller (a sibling take failed)
cancels its job on the host.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from omu.observability import get_logger
from omu.pipeline.rules import caption_bpm_conflicts, strip_tempo_key_tags
from omu.providers.acestep_prompt import (
    acestep_lyrics,
    strip_arabic_diacritics,
    time_signature_param,
)
from omu.providers.audio import Transcript
from omu.providers.music import GeneratedAudio, MusicRequest
from omu.services import spool

RETRY_STATUS = {429, 500, 502, 503, 504, 520, 522, 524}  # 52x: RunPod's proxy (Cloudflare)
log = get_logger("omu.gpu")


class GpuUnavailable(RuntimeError):
    """The GPU service can't be reached: most often the pod is stopped."""


class GpuJobFailed(RuntimeError):
    pass


class SpoolWriteError(GpuJobFailed):
    """An output couldn't be written to the PC's disk; the host keeps its copy."""


@dataclass
class JobResult:
    job_id: str
    gpu_seconds: float
    outputs: dict[str, bytes]  # read back from the verified files on disk
    manifest: list[dict[str, Any]] = field(default_factory=list)
    files: dict[str, Path] = field(default_factory=dict)  # the PC's verified copies


class GpuClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        max_in_flight: int = 2,
        chunk_bytes: int = 8 * 1024 * 1024,
        poll_s: float = 3.0,
        job_timeout_s: float = 600.0,
        retries: int = 3,
        backoff_s: float = 1.0,
        download_attempts: int = 3,
        spool_dir: Path | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._http = http or httpx.AsyncClient(
            base_url=base_url, timeout=httpx.Timeout(60.0, connect=10.0)
        )
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._slots = asyncio.Semaphore(max_in_flight)
        self.chunk = chunk_bytes
        self.poll_s = poll_s
        self.job_timeout_s = job_timeout_s
        self.retries = retries
        self.backoff_s = backoff_s
        self.download_attempts = download_attempts
        # Where verified downloads land on the PC. Never cleaned automatically: the storage
        # sweep reports old spool folders and removes them only on --apply (D-053, D-060).
        self.spool_dir = spool_dir or Path("data/gpu-spool")

    async def _call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        """One request, retried on network errors and transient statuses with backoff."""
        last: Exception | None = None
        headers = self._headers | kw.pop("headers", {})  # kept for every retry (Range!)
        for attempt in range(self.retries + 1):
            try:
                r = await self._http.request(method, path, headers=headers, **kw)
            except httpx.TransportError as exc:
                last = exc
            else:
                if r.status_code == 401:
                    raise GpuJobFailed("the GPU service rejected the API key (ACE_STEP_API_KEY)")
                if r.status_code not in RETRY_STATUS:
                    return r
                last = GpuJobFailed(f"{method} {path}: HTTP {r.status_code}")
            if attempt < self.retries:
                await asyncio.sleep(self.backoff_s * 2**attempt)
        if isinstance(last, httpx.TransportError) or (
            isinstance(last, GpuJobFailed) and "HTTP 5" in str(last)
        ):
            raise GpuUnavailable(
                "The GPU service isn't reachable. Is the pod running? "
                "Check with `python scripts/gpu.py status`."
            ) from None
        raise last or GpuJobFailed(f"{method} {path} failed")

    async def status(self) -> dict[str, Any]:
        r = await self._call("GET", "/v1/status")
        r.raise_for_status()
        data: dict[str, Any] = r.json()
        return data

    async def upload(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        head = await self._call("HEAD", f"/v1/blobs/{sha}")
        offset = int(head.headers.get("Upload-Offset", 0)) if head.status_code == 200 else 0
        if head.headers.get("Upload-Complete") == "true":
            return sha
        while offset < len(data):
            part = data[offset : offset + self.chunk]
            end = offset + len(part) - 1
            r = await self._call(
                "PUT",
                f"/v1/blobs/{sha}",
                content=part,
                headers={"Content-Range": f"bytes {offset}-{end}/{len(data)}"},
            )
            if r.status_code == 409:  # the host has a different offset: ask and resume
                head = await self._call("HEAD", f"/v1/blobs/{sha}")
                offset = int(head.headers.get("Upload-Offset", 0))
                continue
            if r.status_code != 200:
                raise GpuJobFailed(f"upload refused ({r.status_code}): {r.text[:200]}")
            offset = end + 1
        return sha

    async def _download(self, job_id: str, out: dict[str, Any]) -> bytes:
        got = bytearray()
        while len(got) < out["bytes"]:
            end = min(len(got) + self.chunk, out["bytes"]) - 1
            r = await self._call(
                "GET",
                f"/v1/jobs/{job_id}/outputs/{out['name']}",
                headers={"Range": f"bytes={len(got)}-{end}"},
            )
            if r.status_code not in (200, 206):
                raise GpuJobFailed(f"download of {out['name']} failed ({r.status_code})")
            got += r.content if r.status_code == 206 else r.content[len(got) :]
        return bytes(got)

    def _write_verified(self, job_id: str, out: dict[str, Any], data: bytes) -> Path | None:
        """Write to a temp name, fsync, re-hash FROM DISK, then rename into place. Returns the
        final path, or None if the bytes on disk don't match (the caller downloads again).
        Raises SpoolWriteError if the disk write itself fails."""
        folder = self.spool_dir / job_id
        final: Path = folder / str(out["name"])
        tmp = folder / f".{out['name']}.{uuid.uuid4().hex}.part"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with tmp.open("wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            digest = hashlib.sha256(self._read_back(tmp)).hexdigest()
            if digest != out["sha256"]:
                _discard(tmp)
                return None
            os.replace(tmp, final)
            return final
        except OSError as exc:
            _discard(tmp)
            raise SpoolWriteError(
                f"couldn't write {out['name']} to {folder} ({type(exc).__name__}: {exc}); "
                "the GPU host keeps its copy"
            ) from None

    @staticmethod
    def _read_back(path: Path) -> bytes:
        return path.read_bytes()

    async def _land(self, job_id: str, out: dict[str, Any]) -> Path:
        """Download one output and land it verified on disk, downloading again on any
        mismatch (in transit or on disk). The host copy is untouched throughout."""
        for attempt in range(1, self.download_attempts + 1):
            data = await self._download(job_id, out)
            if hashlib.sha256(data).hexdigest() != out["sha256"]:
                log.warning(
                    "gpu.download_corrupted", job_id=job_id, output=out["name"], attempt=attempt
                )
                continue
            path = await asyncio.to_thread(self._write_verified, job_id, out, data)
            if path is not None:
                spool.register(out["sha256"], path)
                return path
            log.warning("gpu.disk_mismatch", job_id=job_id, output=out["name"], attempt=attempt)
        raise GpuJobFailed(
            f"{out['name']} could not be landed intact after {self.download_attempts} attempts; "
            "the GPU host keeps its copy"
        )

    async def run(
        self,
        kind: str,
        params: dict[str, Any],
        inputs: dict[str, bytes],
        key: str,
        timeout_s: float | None = None,
    ) -> JobResult:
        """timeout_s: this job's own limit (voice training runs far longer than a take);
        None: the client's job_timeout_s."""
        async with self._slots:
            shas = {role: await self.upload(data) for role, data in inputs.items()}
            body = {"kind": kind, "params": params, "inputs": shas, "idempotency_key": key}
            r = await self._call("POST", "/v1/jobs", json=body)
            if r.status_code != 202:
                raise GpuJobFailed(
                    f"the GPU service refused the job ({r.status_code}): {r.text[:200]}"
                )
            job = r.json()
            try:
                job = await asyncio.wait_for(
                    self._wait(job["id"]), timeout=timeout_s or self.job_timeout_s
                )
            except (asyncio.CancelledError, TimeoutError):
                # A sibling take failed, or the job ran too long: stop it on the host too.
                await asyncio.shield(self._cancel(job["id"]))
                raise
            if job["status"] != "succeeded":
                await asyncio.shield(self._delete(job["id"]))
                raise GpuJobFailed(f"GPU {kind} job {job['status']}: {job.get('error')}")
            # Land every output on disk, verified from disk, before the host may delete
            # anything. Any failure (or cancellation) here leaves the host copy in place.
            files = {o["name"]: await self._land(job["id"], o) for o in job["outputs"]}
            await self._delete(job["id"])
            outputs = {name: await asyncio.to_thread(p.read_bytes) for name, p in files.items()}
            return JobResult(job["id"], float(job["gpu_seconds"]), outputs, job["outputs"], files)

    async def _wait(self, job_id: str) -> dict[str, Any]:
        while True:
            r = await self._call("GET", f"/v1/jobs/{job_id}")
            r.raise_for_status()
            job: dict[str, Any] = r.json()
            if job["status"] in ("succeeded", "failed", "cancelled"):
                return job
            await asyncio.sleep(self.poll_s)

    async def _cancel(self, job_id: str) -> None:
        try:
            await self._http.post(f"/v1/jobs/{job_id}/cancel", headers=self._headers)
        except httpx.HTTPError:
            log.warning("gpu.cancel_failed", job_id=job_id)  # the 2 h TTL sweep is the backstop

    async def _delete(self, job_id: str) -> None:
        try:
            await self._http.delete(f"/v1/jobs/{job_id}", headers=self._headers)
        except httpx.HTTPError:
            log.warning("gpu.delete_failed", job_id=job_id)


def _discard(path: Path) -> None:
    """Remove a temp file if it's there. Any OS error is ignored: when the folder itself can't
    exist (a file in its place), Linux raises NotADirectoryError, which missing_ok doesn't cover."""
    with contextlib.suppress(OSError):
        path.unlink()


def _lyrics(request: MusicRequest) -> str:
    """ACE-Step's lyrics field: the blueprint's sections as standard tags (D-049, D-142)."""
    return acestep_lyrics(request.structure, request.lyrics)


# ACE-Step's own record of a take, written by omu-gpu beside it (D-145).
REPORT = "acestep.json"


class AceStepMusicGenerator:
    """MUSIC_PROVIDER=ace_step. Ran on a rented RTX 4090 since 2026-10-31 (D-110).

    The settings of D-142 are all off by default; each one changes only what ACE-Step receives,
    never the stored plan."""

    def __init__(
        self,
        client: GpuClient,
        *,
        dit_model: str,
        use_lm: bool = True,
        cot_caption: bool | None = None,
        cot_language: bool | None = None,
        send_time_signature: bool = False,
        strip_arabic_diacritics: bool = False,
    ) -> None:
        self.client = client
        self.dit_model = dit_model
        self.use_lm = use_lm
        self.cot_caption = cot_caption
        self.cot_language = cot_language
        self.send_time_signature = send_time_signature
        self.strip_arabic_diacritics = strip_arabic_diacritics

    async def generate(self, request: MusicRequest) -> GeneratedAudio:
        # Again here, for plans made before D-142.
        tags, _removed = strip_tempo_key_tags(request.style_tags)
        conflicts = caption_bpm_conflicts(request.style_tags, request.bpm)
        if conflicts:
            log.warning("acestep.caption_contradicts_bpm", bpm=request.bpm, conflicts=conflicts)
        lyrics = _lyrics(request)
        if self.strip_arabic_diacritics:
            lyrics = strip_arabic_diacritics(lyrics)
        params: dict[str, Any] = {
            "caption": ", ".join(tags),
            "lyrics": lyrics,
            "duration_s": round(request.duration_s),
            "bpm": request.bpm,
            "key": request.key,
            "seed": request.seed,
            "use_lm": self.use_lm,
            # Sent, not only recorded (D-145): ACE-Step uses it if that model is loaded, else
            # its loaded one; its own report (acestep.json) says which.
            "dit_model": self.dit_model,
        }
        if request.language:  # ACE-Step's vocal_language (D-126); absent: it detects
            params["vocal_language"] = request.language
        if self.send_time_signature:
            params["time_signature"] = time_signature_param(request.time_signature)
        if self.cot_caption is not None:
            params["use_cot_caption"] = self.cot_caption
        if self.cot_language is not None:
            params["use_cot_language"] = self.cot_language
        # One job per take; the seed makes the key unique per take and stable across retries.
        inputs = {"reference": request.reference_audio} if request.reference_audio else {}
        fingerprint = dict(params)
        if request.reference_audio:  # another reference is another job, never a cached one
            fingerprint["reference_sha256"] = hashlib.sha256(request.reference_audio).hexdigest()
        key = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:40]
        result = await self.client.run("generate", params, inputs, key)
        name = next(n for n in result.outputs if n != REPORT)
        data = result.outputs[name]
        out = next(o for o in result.manifest if o["name"] == name)
        report = json.loads(result.outputs[REPORT]) if REPORT in result.outputs else None
        return GeneratedAudio(
            data=data,
            content_type="audio/flac",
            duration_s=float(out.get("duration_s") or request.duration_s),
            seed=request.seed,
            meta={
                "gpu_job_id": result.job_id,
                "gpu_seconds": result.gpu_seconds,
                "dit_model": self.dit_model,
                "output": name,
                **({"acestep": report} if report is not None else {}),
                **({"reference_audio": True} if request.reference_audio else {}),
            },
        )


class GpuStemSeparator:
    """SEPARATION_PROVIDER=demucs: htdemucs_ft on the GPU host. NOT VERIFIED on a real GPU."""

    NAME = "demucs"

    def __init__(self, client: GpuClient) -> None:
        self.client = client

    async def separate(self, audio: bytes) -> dict[str, bytes]:
        key = "stems-" + hashlib.sha256(audio).hexdigest()[:32]
        result = await self.client.run("separate", {}, {"audio": audio}, key)
        return {name.removesuffix(".flac"): data for name, data in result.outputs.items()}


class GpuTranscriber:
    """STT_PROVIDER=faster_whisper: large-v3 on the GPU host. NOT VERIFIED on a real GPU."""

    def __init__(self, client: GpuClient) -> None:
        self.client = client

    async def transcribe(self, audio: bytes) -> Transcript:
        key = "stt-" + hashlib.sha256(audio).hexdigest()[:32]
        result = await self.client.run("transcribe", {}, {"audio": audio}, key)
        data = json.loads(result.outputs["transcript.json"])
        return Transcript(text=str(data.get("text", "")), language=data.get("language"))
