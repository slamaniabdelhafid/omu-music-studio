"""The work behind each job kind. The real backends run only on the GPU host and are
**not verified** until a real GPU runs them; the stub runs anywhere and backs the tests.

- generate: ACE-Step 1.5 through its own API (`uv run acestep-api`, bound to 127.0.0.1:8001,
  with its own internal key). Its request and result fields follow its docs (D-049): submit
  with POST /release_task (multipart, audio as file uploads), poll POST /query_result, fetch
  GET /v1/audio?path=... . ACE-Step's lockfile and code are untouched (a project rule).
- separate: Demucs htdemucs_ft as a subprocess, FLAC stems.
- transcribe: faster-whisper large-v3 (fp16 on CUDA), the transcript as JSON.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import soundfile as sf

from omu_gpu import voice
from omu_gpu.config import Settings
from omu_gpu.jobs import Job

STEMS = ("vocals", "drums", "bass", "other")
# From ACE-Step's result (acestep/api/job_result_payload.py at ca1e85f).
# apps/gpu/setup_voice.sh, beside src/ (the code zip carries the whole apps/gpu folder)
SETUP_VOICE = Path(__file__).resolve().parents[2] / "setup_voice.sh"
ROFORMER_OR_DEMUCS = {"roformer": voice.ROFORMER_MODEL, "demucs": "htdemucs_ft"}
REPORT_KEYS = ("dit_model", "lm_model", "prompt", "metas", "cot_caption", "seed_value")


def _write_flac(path: Path, samples: np.ndarray, rate: int) -> Path:
    sf.write(str(path), samples, rate, format="FLAC", subtype="PCM_16")
    return path


def acestep_form(p: dict[str, Any], *, default_model: str) -> dict[str, str]:
    """The /release_task form for one take. Field names as ACE-Step reads them at the pinned
    commit ca1e85f (acestep/api/http/release_task_param_parser.py). Optional fields are sent only
    when the server asked for them, so ACE-Step's own defaults apply otherwise (D-142)."""
    form: dict[str, str] = {
        "prompt": str(p.get("caption", "")),
        "lyrics": str(p.get("lyrics") or ""),
        "audio_format": "flac",
        "batch_size": str(int(p.get("batch_size") or 1)),
        # ACE-Step reads several seeds as a comma list (api/job_generation_setup.py at ca1e85f).
        "seed": ",".join(str(s) for s in p["seeds"]) if p.get("seeds") else str(p.get("seed", -1)),
        "use_random_seed": "false",
        "task_type": "text2music",
        # The server's choice (D-145). ACE-Step falls back to its loaded model.
        "model": str(p.get("dit_model") or default_model),
        "thinking": "true" if p.get("use_lm", True) else "false",
    }
    if p.get("duration_s") is not None:  # none: ACE-Step's auto length (D-149)
        form["audio_duration"] = str(p["duration_s"])
    if p.get("bpm"):
        form["bpm"] = str(p["bpm"])
    if p.get("key"):
        form["key_scale"] = str(p["key"])
    if p.get("vocal_language"):  # the lyrics' language code (D-126). NOT VERIFIED on a pod
        form["vocal_language"] = str(p["vocal_language"])
    if p.get("time_signature"):
        form["time_signature"] = str(p["time_signature"]).split("/")[0]
    for name in ("use_cot_caption", "use_cot_language"):  # D-142; absent: ACE-Step's default
        if isinstance(p.get(name), bool):
            form[name] = "true" if p[name] else "false"
    return form


class StubBackend:
    """CPU stand-in with the real backends' inputs and outputs (tests, local runs)."""

    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s

    async def run(
        self, job: Job, inputs: dict[str, Path], out_dir: Path, cancel: asyncio.Event
    ) -> list[Path]:
        if self.delay_s:
            try:
                await asyncio.wait_for(cancel.wait(), timeout=self.delay_s)
                return []
            except TimeoutError:
                pass
        rate = 44_100
        if job.kind == "generate":
            seconds = min(float(job.params.get("duration_s", 2.0)), 10.0)
            seed = int(job.params.get("seed", 0))
            t = np.arange(int(rate * seconds)) / rate
            tone = 0.2 * np.sin(2 * math.pi * (220 + seed % 220) * t)
            return [_write_flac(out_dir / "take.flac", np.stack([tone, tone], 1), rate)]
        if job.kind == "separate":
            audio, rate = sf.read(str(inputs["audio"]), always_2d=True)
            return [_write_flac(out_dir / f"{s}.flac", audio * 0.5, rate) for s in STEMS]
        if job.kind == "transcribe":
            path = out_dir / "transcript.json"
            path.write_text(json.dumps({"text": "[stub transcript]", "language": "en"}))
            return [path]
        if job.kind == "setup_voice":
            tools = voice.setup_params(job.params)
            return [_json(out_dir / "setup.json", dict.fromkeys(tools, "ok"))]
        if job.kind == "separate_vocals":
            audio, rate = sf.read(str(inputs["audio"]), always_2d=True)
            return [
                _write_flac(out_dir / "vocals.flac", audio * 0.5, rate),
                _write_flac(out_dir / "instrumental.flac", audio * 0.5, rate),
                _json(out_dir / "separation.json", {"separator": "roformer", "stub": True}),
            ]
        if job.kind == "convert_voice":
            p = voice.convert_params(job.params)
            audio, rate = sf.read(str(inputs["vocal"]), always_2d=True)
            return [
                _write_flac(out_dir / "converted.flac", audio, rate),
                _json(out_dir / "voice.json", _voice_report(p, stub=True)),
            ]
        if job.kind == "train_voice":
            p = voice.train_params(job.params)
            model = out_dir / "voice_model.zip"
            import zipfile

            with zipfile.ZipFile(model, "w") as z:
                z.writestr("model.pth", b"stub")
                z.writestr("model.index", b"stub")
            return [model, _json(out_dir / "train.json", {**p, "stub": True})]
        raise ValueError(f"unknown job kind {job.kind!r}")


def _json(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False))
    return path


def _voice_report(p: dict[str, Any], **extra: Any) -> dict[str, Any]:
    pins = {"applio": "804d930", "seedvc": "51383ef", "yingmusic": "4974a80"}
    return {"converter": p["converter"], "commit": pins[p["converter"]], "settings": p, **extra}


INDEX_MINUTES = 15  # Applio's index for a training stopped at its cap (feature count is small)

# An absolute path (two parts or more), as tools print them.
PATHS = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][^\s\\/:\"']+){2,}")


async def run_tool(
    cmd: list[str],
    cancel: asyncio.Event,
    *,
    cwd: Path | None = None,
    timeout_s: float | None = None,
    name: str | None = None,
) -> bool:
    """Run a tool; False if cancelled or over its time cap (the caller decides), an error with
    the end of its output if it fails. The tool runs in its own process group, and a stop kills
    the whole group: Applio starts train.py as its own child, which would otherwise keep
    training (GPU money) and writing the owner's voice after the job ended."""
    own_group = hasattr(os, "killpg")  # POSIX; on Windows (tests) the plain kill
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,  # Applio reports failures on stdout
        start_new_session=own_group,
    )

    def kill() -> None:
        try:
            if own_group:  # the group outlives its leader: children may still be in it
                getattr(os, "killpg")(proc.pid, getattr(signal, "SIGKILL"))  # noqa: B009
            elif proc.returncode is None:
                proc.kill()
        except ProcessLookupError:
            pass

    waiter = asyncio.create_task(proc.communicate())
    stopper = asyncio.create_task(cancel.wait())
    try:
        done, _ = await asyncio.wait(
            {waiter, stopper}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED
        )
    except asyncio.CancelledError:  # the service is shutting down: nothing may outlive it
        kill()
        stopper.cancel()
        raise
    stopper.cancel()
    if waiter not in done:
        kill()
        await waiter
        return False
    out, _ = waiter.result()
    if own_group:
        kill()  # a child the tool left behind, even on success
    if proc.returncode != 0:
        # The end of what it printed, without file paths: tools print the pod's paths to the
        # owner's model and recordings, and this message reaches the server's logs and the UI.
        tail = PATHS.sub("…", (out or b"").decode(errors="replace")[-400:])
        raise RuntimeError(f"{name or Path(cmd[1]).name} failed ({proc.returncode}): {tail}")
    return True


class GpuBackend:
    """The real work on the GPU host. Not verified until it runs on a real GPU."""

    def __init__(self, settings: Settings, memory: Any = voice.gpu_memory) -> None:
        self.s = settings
        self._whisper: Any = None
        self._gpu = asyncio.Lock()  # one GPU job at a time, also across kinds
        self._memory = memory  # nvidia-smi's free memory (tests pass a fake)

    def _gpu_users(self) -> dict[int, str]:
        names = {os.getpid(): "omu-gpu (this service; Whisper once loaded)"}
        try:
            names[int(self.s.acestep_pid_file.read_text().strip())] = "ACE-Step"
        except (OSError, ValueError):
            pass
        return names

    async def _memory_check(self, kind: str) -> None:
        """Before a voice job (D-203): refuse it with a clear message rather than let the tool
        fail deep inside CUDA (S3: CUBLAS_STATUS_ALLOC_FAILED with ACE-Step holding 11.7 GB)."""
        need = self.s.min_free_gb.get(kind, 0.0)
        if need <= 0:
            return
        memory = await asyncio.to_thread(self._memory)
        if problem := voice.memory_problem(kind, need, memory, self._gpu_users()):
            raise RuntimeError(problem)

    async def run(
        self, job: Job, inputs: dict[str, Path], out_dir: Path, cancel: asyncio.Event
    ) -> list[Path]:
        async with self._gpu:
            if job.kind in voice.VOICE_KINDS:
                await self._memory_check(job.kind)
            if job.kind == "generate":
                if self.s.mode == "voice":
                    raise RuntimeError("this pod runs in voice mode: ACE-Step is not started")
                return await self._generate(job, inputs, out_dir, cancel)
            if job.kind == "separate":
                return await self._separate(inputs["audio"], out_dir, cancel)
            if job.kind == "transcribe":
                return [await asyncio.to_thread(self._transcribe, inputs["audio"], out_dir)]
            if job.kind == "setup_voice":
                return await self._setup_voice(job, out_dir, cancel)
            if job.kind == "separate_vocals":
                return await self._separate_vocals(inputs["audio"], out_dir, cancel)
            if job.kind == "convert_voice":
                return await self._convert_voice(job, inputs, out_dir, cancel)
            if job.kind == "train_voice":
                return await self._train_voice(job, inputs, out_dir, cancel)
        raise ValueError(f"unknown job kind {job.kind!r}")

    async def loaded_models(self) -> dict[str, str | None]:
        """What ACE-Step itself has loaded, from its /health (no key needed at ca1e85f)."""
        if self.s.mode == "voice":
            return {"loaded_model": None, "loaded_lm_model": None,
                    "error": "voice mode: ACE-Step is not started"}  # fmt: skip
        async with httpx.AsyncClient(base_url=self.s.acestep_url, timeout=5) as c:
            r = await c.get("/health")
            r.raise_for_status()
            data = r.json().get("data") or {}
        return {
            "loaded_model": data.get("loaded_model"),
            "loaded_lm_model": data.get("loaded_lm_model"),
        }

    async def _generate(
        self, job: Job, inputs: dict[str, Path], out_dir: Path, cancel: asyncio.Event
    ) -> list[Path]:
        form = acestep_form(job.params, default_model=self.s.acestep_model)
        files = {}
        if "reference" in inputs:
            # Blobs are stored under their sha256 with no extension; ACE-Step keeps the upload's
            # suffix for its temp file, so name it (the server sends FLAC, D-145).
            files["reference_audio"] = ("reference.flac", inputs["reference"].read_bytes())
        headers = {"Authorization": f"Bearer {self.s.acestep_api_key}"}
        async with httpx.AsyncClient(base_url=self.s.acestep_url, timeout=60) as c:
            r = await c.post("/release_task", data=form, files=files or None, headers=headers)
            r.raise_for_status()
            task_id = r.json()["data"]["task_id"]
            while True:
                if cancel.is_set():
                    return []
                await asyncio.sleep(2)
                q = await c.post("/query_result", json={"task_id_list": [task_id]}, headers=headers)
                q.raise_for_status()
                [item] = q.json()["data"]
                if item["status"] == 2:
                    raise RuntimeError(f"ACE-Step task failed: {str(item.get('result'))[:300]}")
                if item["status"] == 1:
                    break
            raw = json.loads(item["result"]) if isinstance(item["result"], str) else item["result"]
            entries = raw if isinstance(raw, list) else [raw]
            result = entries[0]
            # One file per take: a batch lists them in audio_paths (or as several entries).
            urls = result.get("audio_paths") or [e["file"] for e in entries if e.get("file")]
            takes = []
            for n, url in enumerate(urls, 1):
                audio = await c.get(url, headers=headers)
                audio.raise_for_status()
                take = out_dir / ("take.flac" if len(urls) == 1 else f"take_{n}.flac")
                take.write_bytes(audio.content)
                takes.append(take)
        # What ACE-Step says it used (D-145): which DiT and LM, the caption after its CoT step, the
        # metas (language, bpm, key). Not the file path: that's the pod's own.
        report = {k: result.get(k) for k in REPORT_KEYS if k in result}
        report_path = out_dir / "acestep.json"
        report_path.write_text(json.dumps(report, ensure_ascii=False))
        return [*takes, report_path]

    async def _separate(self, audio: Path, out_dir: Path, cancel: asyncio.Event) -> list[Path]:
        cmd = [
            sys.executable,
            "-m",
            "demucs",
            "-n",
            self.s.demucs_model,
            "--flac",
            "-o",
            str(out_dir / "demucs"),
            str(audio),
        ]
        proc = await asyncio.create_subprocess_exec(*cmd, stderr=asyncio.subprocess.PIPE)
        waiter = asyncio.create_task(proc.wait())
        stopper = asyncio.create_task(cancel.wait())
        done, _ = await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if stopper in done:
            proc.kill()
            await waiter
            return []
        stopper.cancel()
        if proc.returncode != 0:
            err = (await proc.stderr.read()).decode(errors="replace")[-300:] if proc.stderr else ""
            raise RuntimeError(f"demucs failed ({proc.returncode}): {err}")
        found = {f.stem: f for f in (out_dir / "demucs").rglob("*.flac")}
        out = []
        for name in STEMS:
            target = out_dir / f"{name}.flac"
            found[name].rename(target)
            out.append(target)
        return out

    def _transcribe(self, audio: Path, out_dir: Path) -> Path:
        if self._whisper is None:
            from faster_whisper import WhisperModel

            self._whisper = WhisperModel(
                self.s.whisper_model, device="cuda", compute_type="float16"
            )
        segments, info = self._whisper.transcribe(str(audio), vad_filter=True)
        text = " ".join(s.text.strip() for s in segments)
        path = out_dir / "transcript.json"
        path.write_text(json.dumps({"text": text, "language": info.language}))
        return path

    # --- voice (D-161): not verified on a GPU ---------------------------------------------------

    async def _setup_voice(self, job: Job, out_dir: Path, cancel: asyncio.Event) -> list[Path]:
        """Install the voice tools (setup_voice.sh, the pinned commits). Each tool's result is in
        setup.json: one failing tool doesn't stop the others. Why a tool failed is in
        setup-errors.json, and the whole install log in setup.log (D-203): the server keeps both.
        The pod keeps its own copy in /workspace/logs/setup_voice*.log until it is terminated."""
        tools = voice.setup_params(job.params)
        status = out_dir / "setup.json"
        reasons = out_dir / "setup-errors.json"
        log = out_dir / "setup.log"
        env_cmd = [
            "env", f"STATUS_FILE={status}", f"REASONS_FILE={reasons}", f"LOG_FILE={log}",
            "bash", str(SETUP_VOICE), *tools,
        ]  # fmt: skip
        await run_tool(env_cmd, cancel, timeout_s=voice.SETUP_MINUTES * 60, name="setup_voice")
        if cancel.is_set():
            return []
        if not await asyncio.to_thread(status.is_file):
            raise RuntimeError("setup_voice.sh wrote no status (over its time cap?)")
        return [status, *[f for f in (reasons, log) if f.is_file()]]

    def _tool(self, name: str) -> tuple[Path, Path]:
        folder = self.s.tools_dir / name
        return folder / ".venv" / "bin" / "python", folder

    async def _separate_vocals(
        self, audio: Path, out_dir: Path, cancel: asyncio.Event
    ) -> list[Path]:
        """Kim's MelBand RoFormer; Demucs if it fails (owner's choice 2026-12-09)."""
        python, folder = self._tool("separator")
        tmp = out_dir / "_sep"
        used, error = "roformer", None
        try:
            exe = python.with_name("audio-separator")
            cmd = voice.separator_cmd(exe, audio, tmp, folder / "models")
            if not await run_tool(cmd, cancel, name="the separator"):
                return []
            found = {f.stem.lower(): f for f in tmp.glob("*.flac")}
            vocals = next(f for k, f in found.items() if "vocals" in k and "instrumental" not in k)
            inst = next(f for k, f in found.items() if f != vocals)
            vocals.rename(out_dir / "vocals.flac")
            inst.rename(out_dir / "instrumental.flac")
        except Exception as exc:  # the fallback; the reason is kept in the report
            used, error = "demucs", f"{type(exc).__name__}: {exc}"[:300]
            stems = await self._separate(audio, out_dir, cancel)
            if not stems:
                return []
            parts = {f.stem: sf.read(str(f), always_2d=True) for f in stems}
            rate = parts["vocals"][1]
            rest = sum(parts[s][0] for s in STEMS if s != "vocals")
            _write_flac(out_dir / "instrumental.flac", rest, rate)
            for s in STEMS:
                if s != "vocals":
                    (out_dir / f"{s}.flac").unlink()
        report = {"separator": used, "model": ROFORMER_OR_DEMUCS[used], "roformer_error": error}
        return [
            out_dir / "vocals.flac",
            out_dir / "instrumental.flac",
            _json(out_dir / "separation.json", report),
        ]

    async def _convert_voice(
        self, job: Job, inputs: dict[str, Path], out_dir: Path, cancel: asyncio.Event
    ) -> list[Path]:
        p = voice.convert_params(job.params)
        private = out_dir / "_private"  # the unpacked model: deleted by the job manager
        model = None
        if "model" in inputs:
            model = voice.safe_unzip(inputs["model"], private / "model", self.s.max_model_bytes)
        python, folder = self._tool(p["converter"])
        work = private / "out"
        work.mkdir(parents=True, exist_ok=True)
        if p["converter"] == "applio":
            assert model is not None
            spec = private / "spec.json"
            spec.write_text(json.dumps({
                "action": "infer", "input": str(inputs["vocal"]), "output": str(work / "out.wav"),
                "pth": str(next(model.glob("*.pth"))), "index": str(next(model.glob("*.index"))),
                **p,
            }))  # fmt: skip
            runner = Path(__file__).with_name("applio_run.py")
            ok = await run_tool(
                [str(python), str(runner), str(spec)], cancel, cwd=folder, name="applio"
            )
        elif p["converter"] == "seedvc":
            ckpt = next(model.glob("*.pth")) if model else None
            cmd = voice.seedvc_convert_cmd(
                python, inputs["vocal"], inputs["target"], work, p, checkpoint=ckpt
            )
            ok = await run_tool(cmd, cancel, cwd=folder, name="seedvc")
        else:
            cmd = voice.yingmusic_cmd(
                python, inputs["vocal"], inputs["target"],
                folder / self.s.yingmusic_checkpoint, job.id, p,
            )  # fmt: skip
            try:
                ok = await run_tool(cmd, cancel, cwd=folder, name="yingmusic")
                if ok:
                    for f in (folder / "outputs" / job.id).glob("*.wav"):
                        f.rename(work / f.name)
            finally:  # the converted vocal is the owner's voice, success or not
                shutil.rmtree(folder / "outputs" / job.id, ignore_errors=True)
        if not ok:
            return []
        wavs = sorted(work.glob("*.wav"))
        if not wavs:
            raise RuntimeError(f"{p['converter']} wrote no audio")
        audio, rate = sf.read(str(wavs[-1]), always_2d=True)
        return [
            _write_flac(out_dir / "converted.flac", audio, rate),
            _json(out_dir / "voice.json", _voice_report(p, fine_tuned=model is not None)),
        ]

    async def _train_voice(
        self, job: Job, inputs: dict[str, Path], out_dir: Path, cancel: asyncio.Event
    ) -> list[Path]:
        """Train under the time cap. Over the cap, the newest saved checkpoint is returned and
        the report says so; with none saved yet, the job fails."""
        p = voice.train_params(job.params)
        if p["trainer"] == "applio":  # the container's usable CPUs, at most 4 (S3, D-203)
            p["cpu_cores"] = voice.applio_cores(p["cpu_cores"])
        private = out_dir / "_private"
        data = voice.safe_unzip(
            inputs["dataset"], private / "dataset", self.s.max_model_bytes, voice.DATASET_SUFFIXES
        )
        python, folder = self._tool(p["trainer"])
        name = f"omu_{job.id[:8]}"
        started = time.monotonic()
        if p["trainer"] == "applio":
            spec = private / "spec.json"
            spec.write_text(
                json.dumps({"action": "train", "name": name, "dataset": str(data), **p})
            )
            runner = Path(__file__).with_name("applio_run.py")
            cmd = [str(python), str(runner), str(spec)]
            run_dir = folder / "logs" / name
        else:
            cmd = voice.seedvc_train_cmd(python, data, name, p)
            run_dir = folder / "runs" / name
        try:
            finished = await run_tool(
                cmd,
                cancel,
                cwd=folder,
                timeout_s=p["max_minutes"] * 60,
                name=f"{p['trainer']} training",
            )
            if cancel.is_set():
                return []
            if p["trainer"] == "applio" and not finished and not any(run_dir.glob("*.index")):
                # Applio builds the index only after train.py ends; stopped at the cap, it has
                # none, and a model without it can't convert. Build it from what was saved.
                spec.write_text(json.dumps({"action": "index", "name": name}))
                await run_tool(
                    cmd, cancel, cwd=folder, timeout_s=INDEX_MINUTES * 60, name="applio index"
                )
                if cancel.is_set():
                    return []
            model = out_dir / "voice_model.zip"
            import zipfile

            with zipfile.ZipFile(model, "w") as z:
                if p["trainer"] == "applio":
                    weights, index = voice.applio_weights(run_dir, name)
                    z.write(weights, "model.pth")
                    z.write(index, "model.index")
                    saved = weights.name
                else:
                    final = run_dir / "ft_model.pth"
                    ckpts = sorted(run_dir.glob("DiT_epoch_*_step_*.pth"))
                    if final.is_file():
                        best = final
                    elif ckpts:
                        best = ckpts[-1]
                    else:
                        raise FileNotFoundError("Seed-VC saved no checkpoint")
                    z.write(best, "model.pth")
                    saved = best.name
            report = {
                **p, "stopped_at_time_cap": not finished, "saved": saved,
                "minutes": round((time.monotonic() - started) / 60, 1),
            }  # fmt: skip
            return [model, _json(out_dir / "train.json", report)]
        finally:  # the training folder holds the owner's voice: never left on the pod
            shutil.rmtree(run_dir, ignore_errors=True)
