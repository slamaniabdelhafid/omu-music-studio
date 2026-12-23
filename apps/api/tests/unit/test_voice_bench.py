"""The voice bake-off (S3, D-163): separate once, train, convert with every arm, clean up and
remix, then blind labels per song. A fake GPU client only: no pod, no database."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from omu.providers.gpu import JobResult
from omu.providers.voice import TRAIN_MARGIN_S
from omu.services import voice_bench as vb

SR = 44_100


def wav(seconds: float = 2.0, hz: float = 220.0) -> bytes:
    t = np.arange(int(seconds * SR)) / SR
    x = np.concatenate([0.2 * np.sin(2 * np.pi * hz * t[: len(t) // 2]), np.zeros(len(t) // 2)])
    buf = io.BytesIO()
    sf.write(buf, np.stack([x, x], 1).astype("float32"), SR, format="WAV")
    return buf.getvalue()


def model_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("model.pth", b"w")
        z.writestr("model.index", b"i")
    return buf.getvalue()


class FakeGpu:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.broken: dict[str, str] = {}

    async def run(
        self, kind: str, params: dict[str, Any], inputs: dict[str, bytes], key: str,
        timeout_s: float | None = None,
    ) -> JobResult:  # fmt: skip
        self.calls.append({"kind": kind, "params": params, "roles": sorted(inputs),
                           "timeout_s": timeout_s})  # fmt: skip
        if kind == "setup_voice":
            out = {
                "setup.json": json.dumps(
                    dict.fromkeys(params["tools"], "ok") | self.broken
                ).encode()
            }
        elif kind == "separate_vocals":
            out = {"vocals.flac": wav(), "instrumental.flac": wav(hz=110),
                   "separation.json": b'{"separator": "roformer"}'}  # fmt: skip
        elif kind == "train_voice":
            out = {"voice_model.zip": model_zip(), "train.json": b'{"saved": "w.pth"}'}
        else:
            out = {"converted.flac": wav(hz=233), "voice.json": json.dumps(params).encode()}
        return JobResult("j", 1.5, out)


def plan(tmp_path: Path, **over: Any) -> vb.Plan:
    (tmp_path / "arabic.wav").write_bytes(wav())
    (tmp_path / "song2.wav").write_bytes(wav(hz=196))
    (tmp_path / "me.wav").write_bytes(wav(6.0))
    rec = tmp_path / "recordings"
    rec.mkdir(exist_ok=True)
    data: dict[str, Any] = {
        "name": "bakeoff",
        "songs": {"arabic": str(tmp_path / "arabic.wav"), "song2": str(tmp_path / "song2.wav")},
        "target": str(tmp_path / "me.wav"),
        "recordings": str(rec),
        "train": [{"name": "applio", "trainer": "applio", "max_minutes": 60}],
        "arms": [
            {"name": "applio", "converter": "applio", "model": "applio"},
            {"name": "seedvc", "converter": "seedvc", "settings": {"steps": 30}},
            {"name": "yingmusic", "converter": "yingmusic"},
        ],
    }
    data.update(over)
    return vb.Plan.model_validate(data)


def fake_dataset(_folder: Path) -> tuple[bytes, list[str]]:
    return model_zip(), ["sing_fr_01.wav"]


def test_the_plan_is_checked_before_any_gpu_time(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no training named"):
        plan(tmp_path, arms=[{"name": "a", "converter": "applio", "model": "missing"}])
    with pytest.raises(ValueError, match="applio needs a trained model"):
        plan(tmp_path, arms=[{"name": "a", "converter": "applio"}])
    with pytest.raises(ValueError, match="target"):
        plan(tmp_path, target=None, arms=[{"name": "s", "converter": "seedvc"}])
    with pytest.raises(ValueError, match="at most 4"):
        plan(tmp_path, arms=[{"name": f"s{i}", "converter": "seedvc"} for i in range(5)])


def test_the_dry_run_lists_every_job_and_the_training_cap(tmp_path: Path) -> None:
    lines = vb.describe(plan(tmp_path), usd_per_hour=0.89)
    text = "\n".join(lines)
    assert "2 separations, 1 training, 6 conversions" in text
    assert "training: at most 60 min" in text and "$0.89" in text
    assert "not measured yet" in text  # conversion times are unknown until S3


async def test_a_run_gives_blind_labels_and_a_sheet_without_arm_names(tmp_path: Path) -> None:
    gpu = FakeGpu()
    out = tmp_path / "out"
    rows = await vb.run(plan(tmp_path), gpu, out, dataset=fake_dataset)  # type: ignore[arg-type]
    assert [c["kind"] for c in gpu.calls].count("convert_voice") == 6
    assert len([r for r in rows if not r.error]) == 6
    train = next(c for c in gpu.calls if c["kind"] == "train_voice")
    assert train["timeout_s"] == 60 * 60 + TRAIN_MARGIN_S
    applio = [c for c in gpu.calls if c["params"].get("converter") == "applio"]
    assert all(c["roles"] == ["model", "vocal"] for c in applio)
    for song in ("arabic", "song2"):
        files = sorted(p.name for p in (out / "listen" / song).iterdir())
        assert files == ["A.flac", "B.flac", "C.flac"]
    key = json.loads((out / "key" / "key.json").read_text())
    assert sorted(key["arabic"].values()) == ["applio", "seedvc", "yingmusic"]
    sheet = (out / "listen" / "SHEET.md").read_text(encoding="utf-8")
    for arm in ("applio", "seedvc", "yingmusic"):
        assert arm not in sheet.lower()
    assert "| arabic | A |" in sheet and "sounds like me" in sheet.lower()
    with zipfile.ZipFile(out / "key" / "models" / "applio.zip") as z:
        assert sorted(z.namelist()) == ["model.index", "model.pth"]
    # Nothing next to listen/ can tell a label's tool: everything else is under key/.
    assert sorted(p.name for p in out.iterdir()) == ["key", "listen"]
    names = [p.name.lower() for p in (out / "listen").rglob("*")]
    assert not any(arm in n for n in names for arm in ("applio", "seedvc", "yingmusic"))
    import soundfile as sf

    times = set()
    for f in (out / "listen" / "arabic").iterdir():
        with sf.SoundFile(str(f)) as snd:
            tags = snd.copy_metadata()
        assert not any(tags.values()), tags  # no tags a tool could have written
        times.add(f.stat().st_mtime)
    assert len(times) == 1  # written in label order, then one shared time: no order to read


async def test_the_time_box_stops_before_the_next_job(tmp_path: Path) -> None:
    ticks = iter([0.0] + [10_000.0] * 50)
    rows = await vb.run(
        plan(tmp_path), FakeGpu(), tmp_path / "o", dataset=fake_dataset,  # type: ignore[arg-type]
        max_minutes=1, clock=lambda: next(ticks),
    )  # fmt: skip
    assert rows == []
    assert (tmp_path / "o" / "key" / "results.json").is_file()  # written even after a stop
    assert (tmp_path / "o" / "listen" / "SHEET.md").is_file()


async def test_setup_comes_first_and_a_tool_that_failed_only_loses_its_arm(tmp_path: Path) -> None:
    gpu = FakeGpu()
    gpu.broken = {"yingmusic": "failed"}
    out = tmp_path / "out"
    rows = await vb.run(plan(tmp_path), gpu, out, dataset=fake_dataset)  # type: ignore[arg-type]
    first = gpu.calls[0]
    assert first["kind"] == "setup_voice"
    assert first["params"]["tools"] == ["separator", "applio", "seedvc", "yingmusic"]
    assert first["timeout_s"] and first["timeout_s"] >= 45 * 60
    ying = [r for r in rows if r.arm == "yingmusic"]
    assert ying and all(r.error == "yingmusic is not installed on the pod" for r in ying)
    assert len([r for r in rows if not r.error]) == 4  # the other two arms, both songs
    assert sorted(p.name for p in (out / "listen" / "arabic").iterdir()) == ["A.flac", "B.flac"]


async def test_a_training_that_cannot_finish_inside_the_time_box_is_not_started(
    tmp_path: Path,
) -> None:
    gpu = FakeGpu()
    minutes = iter([0.0] + [40 * 60.0] * 100)  # 40 min gone at every check after the start
    await vb.run(
        plan(tmp_path), gpu, tmp_path / "o", dataset=fake_dataset,  # type: ignore[arg-type]
        max_minutes=90, clock=lambda: next(minutes),
    )  # fmt: skip
    assert "train_voice" not in [c["kind"] for c in gpu.calls]  # 40 + 60 > 90
