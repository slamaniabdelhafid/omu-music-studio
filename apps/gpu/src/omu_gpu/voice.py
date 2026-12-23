"""Voice jobs (D-161): the owner's own voice only. **Not verified on a GPU.**

- separate_vocals: lead vocal + instrumental with Kim's MelBand RoFormer through
  python-audio-separator (MIT, v0.49.1); Demucs htdemucs_ft is the fallback (vocals + the other
  three stems summed).
- convert_voice: the AI vocal sung again in the owner's voice, by one of
  - applio (MIT, 804d930): a trained RVC model (model.pth + model.index in the model zip);
  - seedvc (GPL-3.0, 51383ef): zero-shot from a target clip, or a fine-tuned checkpoint;
  - yingmusic (code MIT, weights CC-BY-NC-4.0: non-commercial use only, 4974a80): zero-shot.
- train_voice: applio or seedvc, from a zip of the owner's prepared recordings
  (scripts/voice_dataset.py prepare), under a time cap; the result comes back as a zip.

Each tool lives in its own folder with its own venv on the pod (setup_voice.sh), and runs as a
subprocess. Seed-VC's and YingMusic's code is run through their own command lines, never
imported or copied (GPL-3.0, D-161). Applio's functions are called by applio_run.py, run with
Applio's own Python.

The voice model and the recordings are inputs of one job: the job manager deletes them when the
job ends, failed or not (owner's rule 2026-12-09: never kept on the pod, never on a volume).
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

CONVERTERS = ("applio", "seedvc", "yingmusic")
TOOLS = ("separator", "applio", "seedvc", "yingmusic")  # what setup_voice.sh can install
SETUP_MINUTES = 45  # the setup_voice job's time cap
TRAINERS = ("applio", "seedvc")  # YingMusic ships no training code at 4974a80
ROFORMER_MODEL = "vocals_mel_band_roformer.ckpt"  # "MelBand Roformer | Vocals by Kimberley Jensen"
SEEDVC_CONFIG = "configs/presets/config_dit_mel_seed_uvit_whisper_base_f0_44k.yml"
YINGMUSIC_CONFIG = "./configs/YingMusic-SVC.yml"
MAX_TRAIN_MINUTES = 150
MODEL_SUFFIXES = (".pth", ".index", ".json", ".yml", ".yaml")
# Applio's preprocessing and feature extraction run this many workers; extraction runs them as
# threads on the GPU at once. S3 (D-203) worked with 4; the host's count (dozens) failed.
MAX_APPLIO_CORES = 4
VOICE_KINDS = ("separate_vocals", "convert_voice", "train_voice")
DATASET_SUFFIXES = (".wav", ".flac")


def _num(params: dict[str, Any], name: str, default: float, lo: float, hi: float) -> float:
    v = params.get(name, default)
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise ValueError(f"{name} must be a number")
    return float(min(max(v, lo), hi))


def convert_params(params: dict[str, Any]) -> dict[str, Any]:
    """The conversion settings, checked and limited. Defaults are the tools' own suggestions for
    singing; the bake-off may change them."""
    converter = params.get("converter")
    if converter not in CONVERTERS:
        raise ValueError(f"converter must be one of {CONVERTERS}")
    out: dict[str, Any] = {
        "converter": converter,
        "pitch": int(_num(params, "pitch", 0, -12, 12)),  # semitones
    }
    if converter == "applio":
        out["index_rate"] = _num(params, "index_rate", 0.5, 0.0, 1.0)
        out["protect"] = _num(params, "protect", 0.33, 0.0, 0.5)
        out["volume_envelope"] = _num(params, "volume_envelope", 1.0, 0.0, 1.0)
    else:
        default_steps = 30 if converter == "seedvc" else 100  # YingMusic's my_infer.sh uses 100
        out["steps"] = int(_num(params, "steps", default_steps, 10, 100))
        out["cfg_rate"] = _num(params, "cfg_rate", 0.7, 0.0, 1.0)
    return out


def train_params(params: dict[str, Any]) -> dict[str, Any]:
    trainer = params.get("trainer")
    if trainer not in TRAINERS:
        raise ValueError(f"trainer must be one of {TRAINERS}")
    out: dict[str, Any] = {
        "trainer": trainer,
        "max_minutes": int(_num(params, "max_minutes", 90, 5, MAX_TRAIN_MINUTES)),
    }
    if trainer == "applio":
        out["epochs"] = int(_num(params, "epochs", 300, 10, 1000))
        out["save_every"] = int(_num(params, "save_every", 25, 5, 100))
        out["batch_size"] = int(_num(params, "batch_size", 8, 1, 32))
        out["sample_rate"] = 40000
        out["cpu_cores"] = int(_num(params, "cpu_cores", MAX_APPLIO_CORES, 1, MAX_APPLIO_CORES))
    else:
        out["max_steps"] = int(_num(params, "max_steps", 1000, 100, 5000))
        out["save_every"] = int(_num(params, "save_every", 500, 100, 5000))
        out["batch_size"] = int(_num(params, "batch_size", 2, 1, 8))
    return out


def usable_cpus(cgroup: Path = Path("/sys/fs/cgroup")) -> int:
    """The CPUs this container may really use: the affinity mask and the cgroup quota (v2
    cpu.max or v1 cfs_quota_us), not os.cpu_count(), which in a RunPod container is the host's."""
    found = [len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else 0]
    found.append(os.cpu_count() or 1)
    try:
        quota, period = (cgroup / "cpu.max").read_text().split()[:2]
        if quota != "max":
            found.append(math.ceil(int(quota) / int(period)))
    except (OSError, ValueError):
        try:
            q = int((cgroup / "cpu" / "cpu.cfs_quota_us").read_text())
            per = int((cgroup / "cpu" / "cpu.cfs_period_us").read_text())
            if q > 0 and per > 0:
                found.append(math.ceil(q / per))
        except (OSError, ValueError):
            pass
    return max(1, min(n for n in found if n > 0))


def applio_cores(asked: int, usable: int | None = None) -> int:
    """At most MAX_APPLIO_CORES, never more than the container can use."""
    return max(1, min(asked, MAX_APPLIO_CORES, usable if usable is not None else usable_cpus()))


# GPU memory a voice job needs free before it starts (D-203). GUESSES, not measured: S3 measured
# only that separation ran with about 8.4 GB free (ACE-Step and Whisper loaded) and that Applio
# trained with about 20 GB free (ACE-Step stopped). Set per kind with OMU_GPU_MIN_FREE_GB_*;
# 0 turns the check off for that kind.
MIN_FREE_GB = {"separate_vocals": 6.0, "convert_voice": 6.0, "train_voice": 10.0}


def gpu_memory(run: Any = subprocess.run) -> tuple[float, float, list[tuple[int, float]]] | None:
    """(free GB, total GB, [(pid, GB used)]) from nvidia-smi; None if it can't be read."""
    try:
        q = run(
            ["nvidia-smi", "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20, check=True,
        )  # fmt: skip
        free, total = (float(x) / 1024 for x in q.stdout.splitlines()[0].split(",")[:2])
        apps = run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20, check=False,
        )  # fmt: skip
        users = []
        for line in (apps.stdout or "").splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit():
                users.append((int(parts[0]), float(parts[1]) / 1024))
        return free, total, sorted(users, key=lambda u: -u[1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def memory_problem(
    kind: str,
    need_gb: float,
    memory: tuple[float, float, list[tuple[int, float]]] | None,
    names: dict[int, str],
) -> str | None:
    """A clear message when the GPU has too little free memory for this voice job, else None.
    Unknown memory (no nvidia-smi answer) doesn't stop the job."""
    if need_gb <= 0 or memory is None:
        return None
    free, total, users = memory
    if free >= need_gb:
        return None
    using = (
        ", ".join(f"{names.get(pid, f'pid {pid}')} {gb:.1f} GB" for pid, gb in users[:3])
        or "no process listed"
    )
    hint = (
        " ACE-Step holds most of it: for voice work only, start the session with --voice"
        " (no ACE-Step), or make the songs first and convert in a voice session."
        if any(names.get(pid) == "ACE-Step" and gb >= free for pid, gb in users)
        else ""
    )
    return (
        f"not enough free GPU memory for {kind}: {free:.1f} GB free of {total:.1f} GB, it needs "
        f"about {need_gb:g} GB (a guess, not measured). Using it: {using}.{hint}"
    )


def remove_leftovers(tools_dir: Path) -> int:
    """Delete what a crashed or stopped job left in the tools' own folders (training runs and
    YingMusic outputs: the owner's voice). Called when omu-gpu starts. Only OMU's own names."""
    found = [
        *tools_dir.glob("applio/logs/omu_*"),
        *tools_dir.glob("seedvc/runs/omu_*"),
        *[d for d in tools_dir.glob("yingmusic/outputs/*") if d.is_dir()],
    ]
    for d in found:
        shutil.rmtree(d, ignore_errors=True)
    return len(found)


def setup_params(params: dict[str, Any]) -> list[str]:
    """The tools to install, in setup order; only names from TOOLS reach the script."""
    wanted = params.get("tools", list(TOOLS))
    if not isinstance(wanted, list) or any(t not in TOOLS for t in wanted):
        raise ValueError(f"tools must be a list of {TOOLS}")
    return [t for t in TOOLS if t in wanted]


def check_inputs(kind: str, params: dict[str, Any], roles: set[str]) -> None:
    """Refuse a job whose inputs can't work, before it waits in the queue."""
    if kind == "setup_voice":
        setup_params(params)
    if kind == "separate_vocals" and "audio" not in roles:
        raise ValueError("separate_vocals needs an 'audio' input")
    if kind == "convert_voice":
        converter = convert_params(params)["converter"]
        if "vocal" not in roles:
            raise ValueError("convert_voice needs a 'vocal' input")
        if converter == "applio" and "model" not in roles:
            raise ValueError("applio needs the trained voice 'model' input")
        if converter in ("seedvc", "yingmusic") and "target" not in roles:
            raise ValueError(f"{converter} needs a 'target' clip of the owner's voice")
    if kind == "train_voice":
        train_params(params)
        if "dataset" not in roles:
            raise ValueError("train_voice needs a 'dataset' input (a zip of the recordings)")


def safe_unzip(
    archive: Path, dest: Path, max_bytes: int, suffixes: tuple[str, ...] = MODEL_SUFFIXES
) -> Path:
    """Unpack a model or dataset zip: flat names only, known file types, a size limit."""
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        for i in infos:
            p = PurePosixPath(i.filename.replace("\\", "/"))
            if p.is_absolute() or len(p.parts) != 1 or p.name in ("", ".", ".."):
                raise ValueError(f"bad path in the zip: {i.filename!r}")
            if p.suffix.lower() not in suffixes:
                raise ValueError(f"unexpected file type in the zip: {i.filename!r}")
        if sum(i.file_size for i in infos) > max_bytes:
            raise ValueError("the zip is too large once unpacked")
        for i in infos:
            (dest / PurePosixPath(i.filename).name).write_bytes(z.read(i))
    return dest


def separator_cmd(exe: Path, audio: Path, out_dir: Path, model_dir: Path) -> list[str]:
    """python-audio-separator's `audio-separator` command (audio_separator/utils/cli.py:main at
    v0.49.1; that file has no __main__ guard, so `python -m` would do nothing)."""
    names = {"Vocals": "vocals", "Instrumental": "instrumental", "Other": "instrumental"}
    return [
        str(exe), str(audio),
        "--model_filename", ROFORMER_MODEL,
        "--output_format", "FLAC",
        "--output_dir", str(out_dir),
        "--model_file_dir", str(model_dir),
        "--custom_output_names", json.dumps(names),
    ]  # fmt: skip


def seedvc_convert_cmd(
    python: Path, source: Path, target: Path, out_dir: Path, p: dict[str, Any],
    checkpoint: Path | None = None,
) -> list[str]:  # fmt: skip
    """Seed-VC's inference.py at 51383ef (singing: --f0-condition True, 44.1 kHz model)."""
    cmd = [
        str(python), "inference.py",
        "--source", str(source), "--target", str(target), "--output", str(out_dir),
        "--diffusion-steps", str(p["steps"]),
        "--length-adjust", "1.0",
        "--inference-cfg-rate", str(p["cfg_rate"]),
        "--f0-condition", "True",
        "--auto-f0-adjust", "False",
        "--semi-tone-shift", str(p["pitch"]),
        "--fp16", "True",
    ]  # fmt: skip
    if checkpoint is not None:
        cmd += ["--checkpoint", str(checkpoint), "--config", SEEDVC_CONFIG]
    return cmd


def seedvc_train_cmd(python: Path, dataset: Path, run_name: str, p: dict[str, Any]) -> list[str]:
    """Seed-VC's train.py at 51383ef. The result is runs/<run_name>/ft_model.pth."""
    return [
        str(python), "train.py",
        "--config", SEEDVC_CONFIG,
        "--dataset-dir", str(dataset),
        "--run-name", run_name,
        "--batch-size", str(p["batch_size"]),
        "--max-steps", str(p["max_steps"]),
        "--max-epochs", "1000",
        "--save-every", str(p["save_every"]),
        "--num-workers", "0",
        "--gpu", "0",
    ]  # fmt: skip


def yingmusic_cmd(
    python: Path, source: Path, target: Path, checkpoint: Path, expname: str, p: dict[str, Any]
) -> list[str]:
    """YingMusic-SVC's my_inference.py at 4974a80. It writes under ./outputs/<expname>/ and fixes
    the cfg rate (0.7) and the pitch (automatic) itself; no --accompany: OMU remixes."""
    return [
        str(python), "my_inference.py",
        "--source", str(source), "--target", str(target),
        "--diffusion-steps", str(p["steps"]),
        "--checkpoint", str(checkpoint),
        "--expname", expname,
        "--cuda", "0",
        "--fp16", "True",
        "--config", YINGMUSIC_CONFIG,
    ]  # fmt: skip


def applio_weights(exp_dir: Path, name: str) -> tuple[Path, Path]:
    """The newest small weights file (<name>_<epoch>e_<step>s.pth) and the index."""
    weights = sorted(
        exp_dir.glob(f"{name}_*e_*s.pth"),
        key=lambda f: int(f.stem.rsplit("_", 1)[1].rstrip("s")),
    )
    indexes = sorted(exp_dir.glob("*.index"))
    if not weights or not indexes:
        raise FileNotFoundError(f"no trained weights or index in {exp_dir}")
    return weights[-1], indexes[-1]
