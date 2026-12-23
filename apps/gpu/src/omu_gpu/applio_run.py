"""Run Applio's own functions (core.py at 804d930, MIT) from a JSON spec. **Not verified on a GPU.**

Run with Applio's Python, in Applio's folder: `<applio>/.venv/bin/python applio_run.py spec.json`.
Standalone on purpose (Applio's venv has none of omu_gpu). At 804d930 core.py has no command
line, only these functions; they return a message instead of raising, so the result files are
checked here.

spec: {"action": "train", "name", "dataset", "epochs", "save_every", "batch_size", "sample_rate",
        "cpu_cores"}
   or {"action": "index", "name"}: the index alone, for a training stopped at its time cap
       (run_train_script builds it only after train.py ends)
   or {"action": "infer", "input", "output", "pth", "index", "pitch", "index_rate", "protect",
       "volume_envelope"}
"""

from __future__ import annotations

import json
import os
import sys


def main(spec_path: str) -> int:
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)
    sys.path.insert(0, os.getcwd())
    import core  # type: ignore[import-not-found]  # Applio's core.py, from the current folder

    # S3 (2026-12-19, D-203): os.cpu_count() is the host's count in a RunPod container, and Applio
    # runs that many feature-extraction threads on the GPU at once, each with its own cuBLAS
    # workspace: CUBLAS_STATUS_ALLOC_FAILED. omu-gpu sends the capped number (voice.applio_cores).
    cores = int(spec.get("cpu_cores") or min(4, os.cpu_count() or 4))

    def step(message: object) -> None:
        """core.py returns "... failed ..." instead of raising: stop at the first failed step."""
        print(message, flush=True)
        if "failed" in str(message).lower():
            raise SystemExit(1)

    if spec["action"] == "train":
        name, rate = spec["name"], int(spec["sample_rate"])
        step(core.run_preprocess_script(
            model_name=name, dataset_path=spec["dataset"], sample_rate=rate, cpu_cores=cores,
            cut_preprocess="Automatic", process_effects=False, chunk_len=3.0, overlap_len=0.3,
            normalization_mode="none",
        ))  # fmt: skip
        step(core.run_extract_script(
            model_name=name, f0_method="rmvpe", cpu_cores=cores, gpu=0, sample_rate=rate,
            embedder_model="contentvec", include_mutes=2,
        ))  # fmt: skip
        step(core.run_train_script(
            model_name=name, save_every_epoch=int(spec["save_every"]), save_only_latest=True,
            save_every_weights=True, total_epoch=int(spec["epochs"]), sample_rate=rate,
            batch_size=int(spec["batch_size"]), gpu=0, pretrained=True, cleanup=False,
            index_algorithm="Auto", vocoder="HiFi-GAN", checkpointing=False, shutdown_check=False,
        ))  # fmt: skip
        return 0
    if spec["action"] == "index":
        step(core.run_index_script(model_name=spec["name"], index_algorithm="Auto"))
        return 0
    if spec["action"] == "infer":
        step(core.run_infer_script(
            pitch=int(spec["pitch"]), index_rate=float(spec["index_rate"]),
            volume_envelope=float(spec["volume_envelope"]), protect=float(spec["protect"]),
            f0_method="rmvpe", input_path=spec["input"], output_path=spec["output"],
            pth_path=spec["pth"], index_path=spec["index"], f0_autotune=False,
            f0_autotune_strength=1.0, proposed_pitch=False, proposed_pitch_threshold=155.0,
            export_format="WAV", embedder_model="contentvec",
        ))  # fmt: skip
        if not os.path.isfile(spec["output"]):
            print("Applio wrote no output file", file=sys.stderr)
            return 1
        return 0
    print(f"unknown action {spec['action']!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
