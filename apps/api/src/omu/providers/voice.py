"""Voice conversion: the AI vocal sung again in the owner's own voice (D-161, D-162).

VOICE_PROVIDER=off (default): no conversion; a song asking for it fails at stage 8 with a clear
message, never silently in the AI voice. mock: development only (the "conversion" returns the
vocal unchanged; production refuses it). gpu: the GPU service's separate_vocals, convert_voice
and train_voice jobs, **not verified on a GPU**.

Only the owner's voice: a voice model is trained from the owner's own recordings, and the
zero-shot converters get a clip of the owner's voice. Nothing here takes anyone else's.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any, Protocol

from omu.providers.audio_utils import scale_wav
from omu.providers.gpu import GpuClient

SETUP_TIMEOUT_S = 50 * 60  # the pod's setup_voice cap is 45 min
TRAIN_MARGIN_S = 15 * 60  # the pod stops training at its cap; the server waits this much longer


_PATHS = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][^\s\\/:\"']+){2,}")


def short_reason(exc: BaseException) -> str:
    """A short reason for the song page and the log: the first line, with file paths removed
    (a tool's message may name files on the pod, never the owner's data itself)."""
    first = (str(exc).strip().splitlines() or [""])[0]
    return (_PATHS.sub("…", first)[:200] or type(exc).__name__).strip()


@dataclass(frozen=True)
class SeparatedVocals:
    vocals: bytes
    instrumental: bytes
    separator: str
    report: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConvertedVocal:
    audio: bytes
    report: dict[str, Any]


@dataclass(frozen=True)
class VoiceSetup:
    """What setup_voice did: each tool "ok" or "failed", why each failed one failed (its last
    error line), and the whole install log (D-203; older pods send neither)."""

    status: dict[str, str]
    reasons: dict[str, str] = field(default_factory=dict)
    log: bytes = b""


@dataclass(frozen=True)
class TrainedVoice:
    model: bytes  # a zip: model.pth (+ model.index for Applio)
    report: dict[str, Any]


class VoiceConverter(Protocol):
    NAME: str

    async def separate_vocals(self, audio: bytes) -> SeparatedVocals: ...

    async def convert(
        self,
        vocal: bytes,
        *,
        converter: str,
        settings: dict[str, Any],
        model: bytes | None = None,
        target: bytes | None = None,
    ) -> ConvertedVocal: ...

    async def train(
        self, dataset: bytes, *, trainer: str, settings: dict[str, Any]
    ) -> TrainedVoice: ...


class MockVoiceConverter:
    """Development only: halves for stems, the vocal back unchanged. Production refuses it."""

    NAME = "mock"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def separate_vocals(self, audio: bytes) -> SeparatedVocals:
        return SeparatedVocals(scale_wav(audio, 0.5), scale_wav(audio, 0.5), "mock")

    async def convert(
        self,
        vocal: bytes,
        *,
        converter: str,
        settings: dict[str, Any],
        model: bytes | None = None,
        target: bytes | None = None,
    ) -> ConvertedVocal:
        roles = sorted(["vocal"] + (["model"] if model else []) + (["target"] if target else []))
        self.calls.append({"converter": converter, "roles": roles})
        return ConvertedVocal(vocal, {"converter": converter, "settings": settings, "mock": True})

    async def train(
        self, dataset: bytes, *, trainer: str, settings: dict[str, Any]
    ) -> TrainedVoice:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("model.pth", b"mock")
        return TrainedVoice(buf.getvalue(), {"trainer": trainer, "mock": True})


def _key(prefix: str, *parts: bytes | str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else p.encode())
    return f"{prefix}-{h.hexdigest()[:32]}"


class GpuVoiceConverter:
    """The GPU service's voice jobs. NOT VERIFIED on a real GPU."""

    NAME = "gpu"

    def __init__(self, client: GpuClient) -> None:
        self.client = client

    async def setup(self, tools: list[str]) -> dict[str, str]:
        """Install the voice tools on the pod; each tool's result ("ok" or "failed")."""
        return (await self.install(tools)).status

    async def install(self, tools: list[str]) -> VoiceSetup:
        """Install the voice tools on the pod: the results, the reasons and the install log."""
        r = await self.client.run(
            "setup_voice", {"tools": tools}, {}, _key("setup", *tools), timeout_s=SETUP_TIMEOUT_S
        )
        status = {str(k): str(v) for k, v in json.loads(r.outputs["setup.json"]).items()}
        try:
            raw = json.loads(r.outputs.get("setup-errors.json") or b"{}")
        except ValueError:
            raw = {"setup": "the pod's setup-errors.json could not be read"}
        reasons = {str(k): short_reason(RuntimeError(str(v))) for k, v in raw.items()}
        return VoiceSetup(status, reasons, r.outputs.get("setup.log", b""))

    async def separate_vocals(self, audio: bytes) -> SeparatedVocals:
        r = await self.client.run("separate_vocals", {}, {"audio": audio}, _key("vocals", audio))
        report = json.loads(r.outputs.get("separation.json", b"{}"))
        return SeparatedVocals(
            r.outputs["vocals.flac"],
            r.outputs["instrumental.flac"],
            str(report.get("separator", "unknown")),
            report,
        )

    async def convert(
        self,
        vocal: bytes,
        *,
        converter: str,
        settings: dict[str, Any],
        model: bytes | None = None,
        target: bytes | None = None,
    ) -> ConvertedVocal:
        inputs = {"vocal": vocal}
        if model is not None:
            inputs["model"] = model  # sent with every job; the pod deletes it after (D-161)
        if target is not None:
            inputs["target"] = target
        params = {"converter": converter, **settings}
        key = _key("voice", vocal, model or b"", target or b"", json.dumps(params, sort_keys=True))
        r = await self.client.run("convert_voice", params, inputs, key)
        return ConvertedVocal(r.outputs["converted.flac"], json.loads(r.outputs["voice.json"]))

    async def train(
        self, dataset: bytes, *, trainer: str, settings: dict[str, Any]
    ) -> TrainedVoice:
        params = {"trainer": trainer, **settings}
        minutes = float(settings.get("max_minutes", 90))
        r = await self.client.run(
            "train_voice",
            params,
            {"dataset": dataset},
            _key("train", dataset, json.dumps(params, sort_keys=True)),
            timeout_s=minutes * 60 + TRAIN_MARGIN_S,
        )
        return TrainedVoice(r.outputs["voice_model.zip"], json.loads(r.outputs["train.json"]))
