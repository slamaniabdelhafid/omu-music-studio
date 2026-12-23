"""The owner's voice recordings: checked and prepared before any GPU time (D-159).

Only the owner's own voice is recorded (VOICE-PLAN §2). This module never sends anything anywhere:
it reads WAV files from a folder, measures what a dataset needs (sample rate, bit depth, clipping,
background noise, level, pitch range) and cuts long takes at silences into clips of 1 to 30 s, the
length Seed-VC's fine-tuning reads (its README) and a comfortable size for RVC/Applio.

What it cannot judge: room reverb, mouth noise, auto-tune or a voice that isn't the owner's. Those
need ears. The numbers are measurements, not a quality verdict on how the voice will convert.

File names: `<kind>_<lang>_<nn>.wav`, for example `sing_dz_01.wav`.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf

from omu.melody import SR as PITCH_SR
from omu.melody import track_notes
from omu.testaudio import note_name

KINDS = ("sing", "speak", "scale", "room")  # room: 30 s of silence, for the noise floor
LANGS = ("dz", "ar", "fr", "en", "es", "pt", "ru", "xx")  # xx: no words (scales, vowels, room)
NAME_RE = re.compile(r"^(?P<kind>[a-z]+)_(?P<lang>[a-z]{2})_(?P<n>\d{2})\.wav$")

MIN_SR = 44_100
# Formats a phone or another app saves that the check can't read (libsndfile reads WAV here): the
# report says "convert to WAV first" with the line that does it (D-178). Converting a lossy file
# (AAC, MP3) to WAV doesn't bring back what was lost; it only lets the check read it.
NOT_WAV = (
    ".m4a",
    ".aac",
    ".mp3",
    ".mp4",
    ".ogg",
    ".opus",
    ".flac",
    ".webm",
    ".3gp",
    ".amr",
    ".wma",
)


class NotWav(ValueError):
    """A recording in a format the check doesn't read; the message says how to convert it."""


def convert_line(name: str) -> str:
    """The ffmpeg line (PowerShell, from the file's folder) that makes a 24-bit mono WAV of it,
    named for the check when the name already fits, else with a name to fill in."""
    stem = Path(name).stem
    target = f"{stem}.wav" if parse_name(f"{stem}.wav") else "<kind>_<lang>_<nn>.wav"
    return f'ffmpeg -i "{name}" -ac 1 -c:a pcm_s24le "{target}"'


CLIP_LEVEL = 0.999
MAX_CLIPPED_PERCENT = 0.01
NOISE_FAIL_DBFS = -45.0  # background between phrases
NOISE_WARN_DBFS = -55.0
# The singing above the room (loud parts minus pauses, D-177): the owner's Studio takes had a room
# at -55 to -60 dBFS (passing the two lines above) but singing only 23-28 dB above it.
SNR_FAIL_DB = 35.0
SNR_WARN_DB = 40.0
QUIET_DBFS = -30.0  # loud parts quieter than this: too far from the microphone
HOT_PEAK_DBFS = -1.0
FRAME_S = 0.02
# Sung or spoken? Share of the file covered by confident notes held at least SUNG_HELD_S.
# Measured on the owner's takes (2026-12-11): singing 0.17-0.76, speech 0.00-0.05.
SUNG_HELD_S, MIN_SUNG_SHARE = 0.25, 0.10
# A phone's noise gate: the level drops from sound (above GATE_OPEN_DB) to digital silence (below
# GATE_SHUT_DB) within GATE_WITHIN_S, again and again (owner's takes 1 and 2: about 50 a minute).
GATE_OPEN_DB, GATE_SHUT_DB, GATE_WITHIN_S = -70.0, -90.0, 0.2
GATE_MIN_COUNT, GATE_MIN_PER_MIN = 10, 5.0
SILENCE_GAP_S = 0.3
MIN_CLIP_S, MAX_CLIP_S, SPLIT_TARGET_S = 1.0, 30.0, 20.0


def parse_name(name: str) -> tuple[str, str, int] | None:
    m = NAME_RE.match(name)
    if not m or m["kind"] not in KINDS or m["lang"] not in LANGS:
        return None
    return m["kind"], m["lang"], int(m["n"])


def midi_of(name: str) -> int:
    """'A2' -> 45; the inverse of testaudio.note_name for the names it makes."""
    m = re.match(r"^([A-G]#?)(-?\d+)$", name)
    if not m:
        raise ValueError(name)
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    return names.index(m[1]) + 12 * (int(m[2]) + 1)


def _db(v: float) -> float:
    return float(20 * np.log10(max(v, 1e-10)))


def gate_closures(rms: np.ndarray) -> int:
    """How many times the level fell from sound to digital silence within GATE_WITHIN_S."""
    level = 20 * np.log10(np.maximum(rms, 1e-12))
    within = max(1, int(GATE_WITHIN_S / FRAME_S))
    count = 0
    for i in range(1, len(level)):
        if level[i - 1] >= GATE_OPEN_DB > level[i] and np.any(level[i : i + within] < GATE_SHUT_DB):
            count += 1
    return count


def _frames_rms(x: np.ndarray, sr: int) -> np.ndarray:
    n = max(1, int(FRAME_S * sr))
    k = len(x) // n
    if k == 0:
        return np.array([float(np.sqrt(np.mean(x**2)))]) if len(x) else np.array([0.0])
    return np.sqrt(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1))


@dataclass
class FileReport:
    name: str
    verdict: str  # ok | warn | fail
    sample_rate: int
    bits: int | None
    channels: int
    duration_s: float
    peak_dbfs: float
    loud_rms_dbfs: float
    noise_floor_dbfs: float
    clipped_percent: float
    lowest_note: str | None
    highest_note: str | None
    singing_to_noise_db: float | None = None  # loud parts minus the pauses; None: no pause
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, object]:
        return asdict(self)


_BITS = {"PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "FLOAT": 32, "DOUBLE": 64}


def check_file(path: Path) -> FileReport:
    if path.suffix.lower() in NOT_WAV:
        raise NotWav(
            f"{path.name}: a {path.suffix} file; convert it to WAV first: {convert_line(path.name)}"
        )
    info = sf.info(str(path))
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    x = data.mean(axis=1)
    channel_notes: list[tuple[str, str]] = []  # (problem|warning, text)
    if data.shape[1] > 1 and data.size:
        levels = np.sqrt(np.mean(data**2, axis=0))
        live = int(np.argmax(levels))
        silent = [i for i, v in enumerate(levels) if v < levels[live] * 10 ** (-30 / 20)]
        if silent:
            x = data[:, live]  # measure the microphone, not an empty input mixed in
            for i in silent:
                channel_notes.append(("warning", f"channel {i + 1} is silent: record mono"))
        elif float(np.corrcoef(data[:, 0], data[:, 1])[0, 1]) < -0.5:
            channel_notes.append(
                (
                    "problem",
                    "the two channels cancel each other in mono (one is phase-inverted): "
                    "record in mono",
                )
            )
        elif not np.allclose(data[:, 0], data[:, 1], atol=1e-3):
            channel_notes.append(
                ("warning", "stereo with different channels: record in mono, with one microphone")
            )
    rms = _frames_rms(x, sr)
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    clipped = float(np.mean(np.abs(data) >= CLIP_LEVEL) * 100) if data.size else 0.0
    loud = _db(float(np.percentile(rms, 90))) if rms.size else -200.0
    noise = _db(float(np.percentile(rms, 5))) if rms.size else -200.0
    low = high = None
    voiced = x if sr == PITCH_SR else _resample(x, sr, PITCH_SR)
    notes = [n for n in track_notes(voiced) if n.confidence >= 0.5]
    if notes:
        lo, hi = min(n.midi for n in notes), max(n.midi for n in notes)
        low, high = note_name(lo), note_name(hi)
    r = FileReport(
        name=path.name,
        verdict="ok",
        sample_rate=sr,
        bits=_BITS.get(info.subtype),
        channels=info.channels,
        duration_s=round(len(x) / sr, 2),
        peak_dbfs=round(_db(peak), 1),
        loud_rms_dbfs=round(loud, 1),
        noise_floor_dbfs=round(noise, 1),
        clipped_percent=round(clipped, 4),
        lowest_note=low,
        highest_note=high,
    )
    kind = (parse_name(path.name) or ("?", "?", 0))[0]
    if sr < MIN_SR:
        r.problems.append(f"sample rate {sr} Hz: record at 48000 Hz (44100 at least)")
    if r.bits == 16:
        r.warnings.append("16-bit: record in 24-bit next time (better for quiet singing)")
    if path.suffix.lower() != ".wav" or info.format not in ("WAV", "WAVEX"):
        r.problems.append("not a WAV file")
    if clipped > MAX_CLIPPED_PERCENT:
        r.problems.append(
            f"clipping in {clipped:.3f}% of samples: turn the input gain down and record again"
        )
    elif r.peak_dbfs > HOT_PEAK_DBFS:
        r.warnings.append(f"peaks at {r.peak_dbfs} dBFS: leave a little room (about -6 dBFS)")
    has_pause = noise < loud - 20  # some frames well below the singing: a real pause
    if kind != "room" and not has_pause:
        # The room level is the quietest 5 % of the take (`noise` above), so the pause must be
        # longer than that: 4 s for a 1-minute take (D-198; a 2 s pause in 60 s was missed).
        need = max(1, int(np.ceil(len(x) / sr * 0.05)) + 1)
        r.warnings.append(
            "no pause found, so background noise was not measured: "
            f"leave {need} seconds of silence at the start"
        )
    if kind != "room" and has_pause:
        if noise > NOISE_FAIL_DBFS:
            r.problems.append(
                f"background noise {noise:.0f} dBFS between phrases: too loud; turn off fans "
                "and the fridge, or move to a smaller, softer room"
            )
        elif noise > NOISE_WARN_DBFS:
            r.warnings.append(
                f"background noise {noise:.0f} dBFS: usable, but a quieter room is better"
            )
        snr = loud - noise
        r.singing_to_noise_db = round(snr, 1)
        if snr < SNR_FAIL_DB:
            r.problems.append(
                f"the singing is only {snr:.0f} dB above the room (at least {SNR_WARN_DB:.0f} "
                "wanted): sing closer to the microphone (a hand's width, 15-20 cm) and turn "
                "the fan off; raising the gain alone raises the room with you"
            )
        elif snr < SNR_WARN_DB:
            r.warnings.append(
                f"the singing is {snr:.0f} dB above the room: usable; {SNR_WARN_DB:.0f} dB or more "
                "is better (closer to the microphone, or a quieter room)"
            )
    if kind != "room":
        if loud < QUIET_DBFS:
            r.problems.append(
                f"too quiet ({loud:.0f} dBFS; aim for about -20 dBFS): move to 15-20 cm from the "
                "microphone, or raise the gain"
            )
        if kind in ("sing", "scale") and r.duration_s >= 2:
            held = sum(n.duration_s for n in notes if n.duration_s >= SUNG_HELD_S)
            if held / r.duration_s < MIN_SUNG_SHARE:
                r.warnings.append(
                    "no sung notes found (it sounds like speech): sing for this file, or name it "
                    "speak_..."
                )
    elif noise > NOISE_FAIL_DBFS:
        r.problems.append(f"room tone {noise:.0f} dBFS: the room is too noisy; find a quieter one")
    for level, text in channel_notes:
        (r.problems if level == "problem" else r.warnings).append(text)
    closures = gate_closures(rms)
    if closures >= GATE_MIN_COUNT and closures / max(r.duration_s / 60, 1e-9) >= GATE_MIN_PER_MIN:
        r.warnings.append(
            f"the pauses drop to digital silence {closures} times: the recorder's noise reduction "
            "is probably on; turn it off (it changes your voice too)"
        )
    dc = float(np.mean(x)) if x.size else 0.0
    if abs(dc) > 0.01:
        r.warnings.append(f"DC offset {dc:+.3f}: check the interface (a high-pass fixes it)")
    if r.duration_s < MIN_CLIP_S:
        r.warnings.append(
            f"shorter than {MIN_CLIP_S:g} s: too short to train on; record a longer take"
        )
    r.verdict = "fail" if r.problems else "warn" if r.warnings else "ok"
    return r


@dataclass
class FolderReport:
    files: list[FileReport]
    bad_names: list[str]
    minutes_by_kind: dict[str, float]
    lowest_note: str | None
    highest_note: str | None
    duplicates: list[tuple[str, str]] = field(default_factory=list)  # (kept, same audio)
    convert: list[str] = field(default_factory=list)  # phone formats: convert to WAV first


def check_folder(folder: Path) -> FolderReport:
    import hashlib

    files, bad, convert = [], [], []
    minutes: dict[str, float] = {}
    seen: dict[str, str] = {}
    dups: list[tuple[str, str]] = []
    for p in sorted(folder.iterdir()):
        if not p.is_file():
            continue
        if p.suffix.lower() in NOT_WAV:
            convert.append(p.name)
            continue
        parsed = parse_name(p.name)
        if parsed is None:
            bad.append(p.name)
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        if digest in seen:
            dups.append((seen[digest], p.name))
            continue
        seen[digest] = p.name
        r = check_file(p)
        files.append(r)
        minutes[parsed[0]] = minutes.get(parsed[0], 0.0) + r.duration_s / 60
    notes = [n for r in files for n in (r.lowest_note, r.highest_note) if n]
    lo = min(notes, key=midi_of) if notes else None
    hi = max(notes, key=midi_of) if notes else None
    return FolderReport(files, bad, minutes, lo, hi, dups, convert)


def usable(rep: FolderReport) -> list[FileReport]:
    """The takes training uses: passing (warnings allowed), a training kind, no duplicates."""
    return [
        r
        for r in rep.files
        if r.verdict != "fail" and (parse_name(r.name) or ("",))[0] in TRAIN_KINDS
    ]


def render(rep: FolderReport) -> str:
    lines = ["file | verdict | length s | peak dBFS | loud dBFS | noise dBFS | range | notes"]
    for r in rep.files:
        rng = f"{r.lowest_note}-{r.highest_note}" if r.lowest_note else "-"
        notes = "; ".join(r.problems + r.warnings) or "-"
        lines.append(
            f"{r.name} | {r.verdict} | {r.duration_s} | {r.peak_dbfs} | {r.loud_rms_dbfs} | "
            f"{r.noise_floor_dbfs} | {rng} | {notes}"
        )
    total = sum(rep.minutes_by_kind.values())
    lines.append("")
    lines.append(
        f"Minutes: {total:.1f} in all; "
        + ", ".join(f"{k} {v:.1f}" for k, v in sorted(rep.minutes_by_kind.items()))
    )
    train_min = sum(r.duration_s for r in usable(rep)) / 60
    lines.append(
        f"Usable for training: {train_min:.1f} min "
        "(about 10 min for the test, 25 to 35 min for the full set)"
    )
    for kept, same in rep.duplicates:
        lines.append(f"Skipped, the same audio: {kept} = {same}")
    if rep.lowest_note:
        lines.append(f"Sung range found: {rep.lowest_note} to {rep.highest_note}")
    if rep.bad_names:
        lines.append(
            "Not checked, the name doesn't follow <kind>_<lang>_<nn>.wav: "
            + ", ".join(rep.bad_names)
        )
    if rep.convert:
        lines += [
            "",
            f"Convert to WAV first ({len(rep.convert)} file(s); the check reads WAV only). In "
            "PowerShell, in this folder, one line per file (your original stays as it is):",
        ]
        lines += [f"  {convert_line(n)}" for n in rep.convert]
    todo = [r for r in rep.files if r.problems or r.warnings]
    if todo:
        lines += ["", "What to do, file by file:"]
        for r in todo:
            if r.problems:
                also = (" Also: " + "; ".join(r.warnings) + ".") if r.warnings else ""
                lines.append(f"- {r.name}: record it again. " + "; ".join(r.problems) + "." + also)
            else:
                lines.append(f"- {r.name}: you can keep it. " + "; ".join(r.warnings) + ".")
    fails = [r.name for r in rep.files if r.verdict == "fail"]
    if fails:
        result = "re-record " + ", ".join(fails)
    elif not rep.files and rep.convert:
        result = "nothing checked yet: convert the files above to WAV, then run the check again"
    else:
        result = "no file failed"
    if rep.convert and rep.files:
        result += f"; {len(rep.convert)} file(s) not checked until converted to WAV"
    lines.append("Result: " + result)
    return "\n".join(lines)


def _resample(x: np.ndarray, sr: int, target: int) -> np.ndarray:
    if sr == target:
        return x
    import librosa  # already a dependency (D-054)

    return np.asarray(librosa.resample(x, orig_sr=sr, target_sr=target), dtype="float32")


def _segments(x: np.ndarray, sr: int) -> list[tuple[int, int]]:
    """Sung or spoken stretches between silences of at least SILENCE_GAP_S."""
    rms = _frames_rms(x, sr)
    n = max(1, int(FRAME_S * sr))
    # Voiced: within 35 dB of the loud parts, and above -50 dBFS. (A take with no silence at all
    # has a "floor" as loud as its singing, so the floor alone can't set the threshold.)
    threshold = max(float(np.percentile(rms, 90)) * 10 ** (-35 / 20), 10 ** (-50 / 20))
    voiced = rms > threshold
    gap = int(SILENCE_GAP_S / FRAME_S)
    segs: list[tuple[int, int]] = []
    start = None
    silent = 0
    for i, v in enumerate(voiced):
        if v:
            if start is None:
                start = i
            silent = 0
        elif start is not None:
            silent += 1
            if silent >= gap:
                segs.append((start * n, (i - silent + 1) * n))
                start, silent = None, 0
    if start is not None:
        segs.append((start * n, len(x)))
    return segs


def prepare(files: list[Path], out: Path, sr: int = 44_100) -> list[Path]:
    """Mono clips of 1 to 30 s, cut at silences; long stretches split evenly. Returns the clips."""
    out.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []
    for f in files:
        data, rate = sf.read(str(f), dtype="float32", always_2d=True)
        x = _resample(data.mean(axis=1), rate, sr)
        pad = int(0.1 * sr)
        k = 0
        for a, b in _segments(x, sr):
            a, b = max(0, a - pad), min(len(x), b + pad)
            length = (b - a) / sr
            if length < MIN_CLIP_S:
                continue
            pieces = max(1, int(np.ceil(length / SPLIT_TARGET_S))) if length > MAX_CLIP_S else 1
            edges = np.linspace(a, b, pieces + 1).astype(int)
            for s, e in itertools.pairwise(edges):
                k += 1
                path = out / f"{f.stem}_{k:03d}.wav"
                sf.write(str(path), x[s:e], sr, subtype="PCM_24")
                made.append(path)
    return made


TRAIN_KINDS = ("sing", "scale", "speak")  # room tone is for checking noise, never for training


def dataset_zip(folder: Path, sr: int = 44_100) -> tuple[bytes, list[str]]:
    """The training zip for train_voice: clips cut from the takes that pass the check (warnings
    allowed, failures left out), flat names. Returns the zip and the takes used."""
    import io
    import tempfile
    import zipfile

    used = [r.name for r in usable(check_folder(folder))]
    if not used:
        raise ValueError(f"no recording in {folder} passes the check (see `check`)")
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp:
        clips = prepare([folder / n for n in used], Path(tmp), sr)
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for c in clips:
                z.write(c, c.name)
    return buf.getvalue(), used
