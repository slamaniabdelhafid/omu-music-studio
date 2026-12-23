"""The owner's voice recordings, checked before any GPU time (D-159). Fake audio only."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from omu import voice_dataset as vd

SR = 48_000


def tone(seconds: float, hz: float = 220.0, amp: float = 0.3, sr: int = SR) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    return (amp * np.sin(2 * np.pi * hz * t)).astype("float32")


def glide(seconds: float, lo: float, hi: float, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    f = lo * (hi / lo) ** (t / seconds)
    return (amp * np.sin(2 * np.pi * np.cumsum(f) / SR)).astype("float32")


def write(path: Path, x: np.ndarray, sr: int = SR, subtype: str = "PCM_24") -> Path:
    sf.write(path, x, sr, subtype=subtype)
    return path


def test_names_follow_the_pattern() -> None:
    assert vd.parse_name("sing_dz_01.wav") == ("sing", "dz", 1)
    assert vd.parse_name("room_xx_01.wav") == ("room", "xx", 1)
    for bad in ("song.wav", "sing_dz_1.mp3", "shout_dz_01.wav", "sing_klingon_01.wav"):
        assert vd.parse_name(bad) is None


def test_a_clean_take_passes(tmp_path: Path) -> None:
    quiet = np.random.default_rng(0).normal(0, 1e-4, SR).astype("float32")  # -80 dBFS hiss
    x = np.concatenate([quiet, glide(8, 110, 440), quiet])
    r = vd.check_file(write(tmp_path / "sing_dz_01.wav", x))
    assert r.verdict == "ok", r.problems
    assert r.sample_rate == SR and r.bits == 24 and not r.problems
    assert r.lowest_note and r.highest_note  # pitch range read
    assert vd.midi_of(r.lowest_note) <= 46 and vd.midi_of(r.highest_note) >= 68  # A2..A4 glide


@pytest.mark.parametrize(
    ("x", "kw", "problem"),
    [
        (np.clip(tone(3, amp=1.4), -1, 1), {}, "clipping"),
        (  # hiss heard in the pause before the singing
            np.concatenate([np.zeros(SR, "float32"), tone(3)])
            + np.random.default_rng(1).normal(0, 0.02, 4 * SR).astype("float32"),
            {},
            "noise",
        ),
        (tone(3, amp=0.003), {}, "too quiet"),
        (tone(3, sr=22_050), {"sr": 22_050}, "sample rate"),
        (tone(3), {"subtype": "PCM_16"}, "16-bit"),
    ],
)
def test_problems_are_named(tmp_path: Path, x: np.ndarray, kw: dict, problem: str) -> None:
    sr = kw.get("sr", SR)
    p = write(tmp_path / "sing_dz_01.wav", x, sr=sr, subtype=kw.get("subtype", "PCM_24"))
    r = vd.check_file(p)
    text = " ".join(r.problems + r.warnings).lower()
    assert problem in text, (problem, r)


def test_a_folder_report_adds_up_minutes_and_flags_bad_names(tmp_path: Path) -> None:
    write(tmp_path / "sing_dz_01.wav", glide(6, 150, 300))
    write(tmp_path / "speak_ar_01.wav", tone(4))
    write(tmp_path / "my song.wav", tone(1))
    rep = vd.check_folder(tmp_path)
    assert rep.minutes_by_kind == {"sing": pytest.approx(0.1), "speak": pytest.approx(4 / 60)}
    assert rep.bad_names == ["my song.wav"]
    assert "my song.wav" in vd.render(rep)


def test_prepare_cuts_long_takes_at_silences_into_clips_of_1_to_30_seconds(tmp_path: Path) -> None:
    gap = np.zeros(int(0.6 * SR), dtype="float32")
    parts = [
        glide(12, 150, 300),
        gap,
        glide(25, 120, 260),
        gap,
        tone(0.3),
        gap,
        glide(40, 130, 330),
    ]
    src = write(tmp_path / "sing_dz_01.wav", np.concatenate(parts))
    out = tmp_path / "clips"
    clips = vd.prepare([src], out, sr=44_100)
    lengths = [sf.info(c).duration for c in clips]
    assert clips and all(1.0 <= d <= 30.0 for d in lengths), lengths
    assert all(sf.info(c).samplerate == 44_100 for c in clips)
    assert sum(lengths) >= 12 + 25 + 40 - 2  # nothing sung is dropped, except the 0.3 s blip
    assert all(c.name.startswith("sing_dz_01_") for c in clips)


def test_a_take_without_pauses_is_not_called_noisy(tmp_path: Path) -> None:
    r = vd.check_file(write(tmp_path / "sing_dz_01.wav", tone(4)))
    assert r.verdict != "fail", r.problems
    assert any("no pause" in w for w in r.warnings)


def test_the_pause_advice_is_long_enough_for_the_take(tmp_path: Path) -> None:
    # D-198: the room level is the quietest 5 % of the take, so a 2 s pause in a 60 s take is
    # missed; the warning names a pause that is found when it is recorded.
    hiss = np.random.default_rng(0).normal(0, 1e-4, 60 * SR).astype("float32")
    short = np.concatenate([hiss[: 2 * SR], glide(58, 110, 440)])
    r = vd.check_file(write(tmp_path / "sing_dz_01.wav", short))
    advice = next(w for w in r.warnings if "no pause" in w)
    assert "leave 4 seconds of silence" in advice
    long = np.concatenate([hiss[: 4 * SR], glide(56, 110, 440)])
    r = vd.check_file(write(tmp_path / "sing_dz_02.wav", long))
    assert not any("no pause" in w for w in r.warnings), r.warnings


def test_the_training_zip_holds_clips_from_passing_takes_only(tmp_path: Path) -> None:
    import io
    import zipfile

    phrase = np.concatenate([tone(4.0), np.zeros(SR // 2, "float32"), tone(4.0, 330)])
    write(tmp_path / "sing_fr_01.wav", phrase)
    write(tmp_path / "speak_en_01.wav", phrase[::-1].copy())  # a different take
    write(tmp_path / "room_xx_01.wav", tone(3.0, amp=0.001))  # room tone: never trained on
    write(tmp_path / "sing_fr_02.wav", np.clip(phrase * 20, -1, 1))  # clipped: fails the check
    data, used = vd.dataset_zip(tmp_path)
    assert used == ["sing_fr_01.wav", "speak_en_01.wav"]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
    assert names and all(n.endswith(".wav") and "/" not in n for n in names)
    assert {n.split("_0")[0] for n in names} == {"sing_fr", "speak_en"}


def test_no_usable_take_is_an_error(tmp_path: Path) -> None:
    write(tmp_path / "room_xx_01.wav", tone(3.0, amp=0.001))
    with pytest.raises(ValueError, match="no recording"):
        vd.dataset_zip(tmp_path)


def test_a_silent_second_channel_is_named_and_the_live_one_is_measured(tmp_path: Path) -> None:
    phrase = np.concatenate([tone(2.0), np.zeros(SR // 2, "float32"), tone(2.0)])
    r = vd.check_file(write(tmp_path / "sing_fr_01.wav", np.stack([phrase, phrase * 0], axis=1)))
    assert any("channel 2 is silent" in w for w in r.warnings)
    mono = vd.check_file(write(tmp_path / "sing_fr_02.wav", phrase))
    assert abs(r.loud_rms_dbfs - mono.loud_rms_dbfs) < 0.5  # not halved by the empty channel


def test_channels_that_cancel_in_mono_fail(tmp_path: Path) -> None:
    phrase = np.concatenate([tone(2.0), np.zeros(SR // 2, "float32"), tone(2.0)])
    r = vd.check_file(write(tmp_path / "sing_fr_01.wav", np.stack([phrase, -phrase], axis=1)))
    assert r.verdict == "fail" and any("cancel" in p for p in r.problems)


def test_dc_offset_and_very_short_takes_are_warned(tmp_path: Path) -> None:
    phrase = np.concatenate([tone(2.0), np.zeros(SR // 2, "float32"), tone(2.0)])
    r = vd.check_file(write(tmp_path / "sing_fr_01.wav", phrase + 0.05))
    assert any("DC offset" in w for w in r.warnings)
    short = vd.check_file(write(tmp_path / "sing_fr_02.wav", tone(0.6)))
    assert any("shorter than 1 s" in w for w in short.warnings)


def test_the_report_counts_usable_minutes_and_spots_duplicates(tmp_path: Path) -> None:
    phrase = np.concatenate([tone(30.0), np.zeros(SR // 2, "float32"), tone(29.5, 330)])
    write(tmp_path / "sing_fr_01.wav", phrase)
    write(tmp_path / "sing_fr_02.wav", phrase)  # the same take saved twice
    write(tmp_path / "room_xx_01.wav", tone(3.0, amp=0.001))
    rep = vd.check_folder(tmp_path)
    assert rep.duplicates == [("sing_fr_01.wav", "sing_fr_02.wav")]
    text = vd.render(rep)
    assert "Usable for training: 1.0 min" in text  # the duplicate counted once, room tone never
    assert "about 10 min for the test" in text
    assert "same audio: sing_fr_01.wav = sing_fr_02.wav" in text


def test_the_report_says_what_to_do_file_by_file(tmp_path: Path) -> None:
    """Owner's work order 2, item 8: per file, in simple English, what to fix."""
    write(tmp_path / "sing_dz_01.wav", np.clip(tone(3, amp=1.4), -1, 1))  # clipping: fail
    write(tmp_path / "sing_dz_02.wav", tone(3), subtype="PCM_16")  # 16-bit: warn
    write(tmp_path / "sing_dz_03.wav", np.concatenate([np.zeros(SR, "float32"), tone(3)]))
    text = vd.render(vd.check_folder(tmp_path))
    todo = text[text.index("What to do, file by file:") :]
    assert "sing_dz_01.wav: record it again." in todo and "turn the input gain down" in todo
    assert "sing_dz_02.wav: you can keep it." in todo and "24-bit" in todo
    assert "sing_dz_03.wav" not in todo  # nothing to fix: not listed


def test_an_extensible_wav_is_a_wav(tmp_path: Path) -> None:
    """ffmpeg writes 24-bit WAV as WAVE_FORMAT_EXTENSIBLE ('WAVEX'); the checker refused it as
    'not a WAV file' on the owner's first converted takes (2026-12-11)."""
    p = tmp_path / "sing_dz_01.wav"
    sf.write(
        p, np.concatenate([np.zeros(SR, "float32"), tone(3)]), SR, subtype="PCM_24", format="WAVEX"
    )
    assert sf.info(str(p)).format == "WAVEX"
    r = vd.check_file(p)
    assert not any("not a WAV" in x for x in r.problems), r.problems


def speechlike(seconds: float, amp: float = 0.3, gap: float = 0.08) -> np.ndarray:
    """Short syllables (0.12 s) on changing pitches with gaps: pitched, but no held note."""
    rng = np.random.default_rng(7)
    parts: list[np.ndarray] = []
    while sum(len(p) for p in parts) < seconds * SR:
        parts.append(tone(0.12, hz=float(rng.uniform(100, 180)), amp=amp))
        parts.append(np.zeros(int(gap * SR), "float32"))
    return np.concatenate(parts)[: int(seconds * SR)]


def test_a_sing_file_with_only_speech_is_flagged(tmp_path: Path) -> None:
    """Owner, 2026-12-11: take 3 was named for singing but held no sung note."""
    x = np.concatenate([np.zeros(SR, "float32"), speechlike(6)])
    r = vd.check_file(write(tmp_path / "sing_dz_01.wav", x))
    assert any("no sung notes" in w for w in r.warnings), r.warnings


def test_held_notes_count_as_singing_and_speech_files_are_not_asked_to_sing(tmp_path: Path) -> None:
    sung = vd.check_file(
        write(tmp_path / "sing_dz_01.wav", np.concatenate([np.zeros(SR, "float32"), tone(3)]))
    )
    assert not any("no sung notes" in w for w in sung.warnings), sung.warnings
    spoken = vd.check_file(
        write(
            tmp_path / "speak_dz_01.wav", np.concatenate([np.zeros(SR, "float32"), speechlike(6)])
        )
    )
    assert not any("no sung notes" in w for w in spoken.warnings), spoken.warnings


def test_pauses_cut_to_digital_silence_again_and_again_are_flagged(tmp_path: Path) -> None:
    """A phone's noise gate (owner's takes 1 and 2): every pause drops to exact silence."""
    phrase = np.concatenate([tone(0.6), np.zeros(int(0.4 * SR), "float32")])
    gated = np.concatenate([np.zeros(SR, "float32")] + [phrase] * 30)
    r = vd.check_file(write(tmp_path / "sing_dz_01.wav", gated))
    assert any("noise reduction" in w for w in r.warnings), r.warnings
    # One ordinary silent lead-in is not a gate.
    one = vd.check_file(
        write(tmp_path / "sing_dz_02.wav", np.concatenate([np.zeros(SR, "float32"), tone(3)]))
    )
    assert not any("noise reduction" in w for w in one.warnings), one.warnings


def test_too_quiet_says_the_target_level(tmp_path: Path) -> None:
    r = vd.check_file(write(tmp_path / "sing_dz_01.wav", tone(3, amp=0.003)))
    text = " ".join(r.problems)
    assert "too quiet" in text and "-20 dBFS" in text, r.problems


def test_a_failing_file_also_lists_its_warnings(tmp_path: Path) -> None:
    """A take that is too quiet AND gated must say both (the owner's takes 1 and 2)."""
    phrase = np.concatenate([tone(0.6, amp=0.003), np.zeros(int(0.4 * SR), "float32")])
    write(tmp_path / "sing_dz_01.wav", np.concatenate([np.zeros(SR, "float32")] + [phrase] * 30))
    todo = vd.render(vd.check_folder(tmp_path)).split("What to do, file by file:")[1]
    assert "record it again" in todo and "too quiet" in todo
    assert "Also:" in todo and "noise reduction" in todo


def sung_over_room(singing_dbfs: float, room_dbfs: float) -> np.ndarray:
    """A second of room, 8 s of singing at `singing_dbfs` RMS, a second of room: the room's noise
    at `room_dbfs` RMS runs under all of it, as a fan does."""
    amp = 10 ** (singing_dbfs / 20) * np.sqrt(2)
    room = np.random.default_rng(4).normal(0, 10 ** (room_dbfs / 20), 10 * SR).astype("float32")
    silence = np.zeros(SR, "float32")
    return np.concatenate([silence, glide(8, 110, 440, amp=amp), silence]) + room


@pytest.mark.parametrize(
    ("room", "verdict", "says"),
    [
        (-50.0, "fail", "only 30 dB above the room"),  # the owner's Studio takes: 23-28 dB
        (-57.0, "warn", "37 dB above the room"),
        (-65.0, "ok", None),
    ],
)
def test_the_singing_must_stand_well_above_the_room(
    tmp_path: Path, room: float, verdict: str, says: str | None
) -> None:
    """The level of the room matters less than how far the singing stands above it (D-177): the
    owner's room at -55 to -60 dBFS passed the noise check, but with phrases peaking at only -18 to
    -28 dBFS the singing was 23-28 dB above it, and every later lift raised the fan with it."""
    r = vd.check_file(write(tmp_path / "sing_dz_01.wav", sung_over_room(-20.0, room)))
    text = " ".join(r.problems + r.warnings)
    ratio = r.singing_to_noise_db
    assert ratio is not None and abs(ratio - (-20.0 - room)) < 1.5, ratio
    if verdict == "fail":
        assert any(says in p for p in r.problems), r.problems
    elif verdict == "warn":
        assert not any("above the room" in p for p in r.problems), r.problems
        assert any(says in w for w in r.warnings), r.warnings
    else:
        assert "above the room" not in text, text


def test_a_phone_m4a_is_named_with_the_line_that_converts_it(tmp_path: Path) -> None:
    """The owner's phone records .m4a, which the check can't read: it says "convert to WAV first"
    and gives the ffmpeg line, instead of an unreadable-format error or "bad name" (D-178)."""
    write(tmp_path / "sing_dz_01.wav", glide(6, 150, 300))
    (tmp_path / "1.m4a").write_bytes(b"\x00\x00\x00\x20ftypM4A ")  # not decodable: never opened
    (tmp_path / "sing_dz_02.m4a").write_bytes(b"\x00\x00\x00\x20ftypM4A ")
    rep = vd.check_folder(tmp_path)
    assert rep.convert == ["1.m4a", "sing_dz_02.m4a"]
    assert rep.bad_names == []
    text = vd.render(rep)
    assert "Convert to WAV first" in text
    assert 'ffmpeg -i "sing_dz_02.m4a" -ac 1 -c:a pcm_s24le "sing_dz_02.wav"' in text
    assert 'ffmpeg -i "1.m4a" -ac 1 -c:a pcm_s24le "<kind>_<lang>_<nn>.wav"' in text
    assert "2 file(s) not checked until converted to WAV" in text
    only = tmp_path / "only"
    only.mkdir()
    (only / "1.m4a").write_bytes(b"\x00\x00\x00\x20ftypM4A ")
    assert "Result: nothing checked yet" in vd.render(vd.check_folder(only))


def test_checking_an_m4a_directly_says_convert_it_first(tmp_path: Path) -> None:
    p = tmp_path / "sing_dz_01.m4a"
    p.write_bytes(b"\x00\x00\x00\x20ftypM4A ")
    with pytest.raises(vd.NotWav, match="convert it to WAV first"):
        vd.check_file(p)
