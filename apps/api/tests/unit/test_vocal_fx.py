"""The converted vocal's clean-up and remix (D-160): fake audio only, no GPU, no model."""

from __future__ import annotations

import numpy as np
import pytest
from scipy.signal import butter, sosfilt

from omu import vocal_fx as fx

SR = 44_100
RNG = np.random.default_rng(7)


def tone(seconds: float, hz: float = 220.0, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    x = amp * (np.sin(2 * np.pi * hz * t) + 0.3 * np.sin(2 * np.pi * 2 * hz * t))
    return x.astype("float32")


def phrases(n: int = 4, on: float = 1.2, off: float = 0.6, amp: float = 0.2) -> np.ndarray:
    parts = []
    for i in range(n):
        parts += [tone(on, 180 + 40 * i, amp), np.zeros(int(off * SR), "float32")]
    return np.concatenate(parts)


def stereo(x: np.ndarray) -> np.ndarray:
    return np.stack([x, x], axis=1)


def rms_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-12))


def test_alignment_finds_the_delay_of_the_converted_vocal() -> None:
    original = phrases()
    delay = int(0.037 * SR)
    converted = np.concatenate([np.zeros(delay, "float32"), original])[: len(original)]
    shift = fx.find_offset(converted, original, SR)
    assert shift == pytest.approx(delay, abs=int(0.002 * SR))
    aligned = fx.shift(converted, -shift)
    assert len(aligned) == len(converted)
    assert np.corrcoef(aligned[SR:-SR], original[SR:-SR])[0, 1] > 0.95


def test_level_matches_the_original_vocal_on_its_sung_parts() -> None:
    original = phrases(amp=0.2)
    converted = phrases(amp=0.2 * 10 ** (-10 / 20))
    gain_db = fx.level_gain_db(converted, original, SR)
    assert gain_db == pytest.approx(10, abs=0.5)


def test_eq_moves_toward_the_originals_tone_within_limits() -> None:
    flat = RNG.normal(0, 0.05, 6 * SR).astype("float32")
    sos = butter(2, [2500, 4000], btype="bandpass", fs=SR, output="sos")
    bumped = (flat + 1.0 * sosfilt(sos, flat)).astype("float32")  # about +6 dB around 3 kHz
    gains = fx.eq_gains(flat, bumped, SR, max_db=6.0)
    near_3k = [g for f, g in gains if 2500 <= f <= 4000]
    far = [g for f, g in gains if f <= 500]
    assert min(near_3k) > 2.0 and all(abs(g) < 1.5 for g in far)
    assert all(abs(g) <= 6.0 for _, g in gains)
    out = fx.apply_eq(flat, SR, gains)
    assert len(out) == len(flat)
    after = dict(fx.eq_gains(out, bumped, SR, max_db=12.0))
    assert max(abs(after[f]) for f, _ in gains if 2500 <= f <= 4000) < 2.0


def test_breaths_between_phrases_are_turned_down_and_singing_is_not() -> None:
    sung = phrases(n=3, on=1.0, off=0.5)
    x = sung.copy()
    breath = RNG.normal(0, 0.02, int(0.3 * SR)).astype("float32")  # noisy, quiet, unpitched
    starts = [int(1.1 * SR), int(2.6 * SR)]
    for s in starts:
        x[s : s + len(breath)] += breath
    out, reduced_s = fx.soften_breaths(x, SR, amount_db=8.0)
    for s in starts:
        seg = slice(s + 2000, s + len(breath) - 2000)
        assert rms_db(out[seg]) < rms_db(x[seg]) - 4.0
    assert rms_db(out[: SR // 2]) == pytest.approx(rms_db(x[: SR // 2]), abs=0.3)
    assert reduced_s > 0.3


def test_a_drier_converted_vocal_gets_the_originals_space_back() -> None:
    dry = phrases()
    t = np.arange(int(1.2 * SR)) / SR
    ir = RNG.normal(0, 1, len(t)) * np.exp(-6.9 * t / 0.8)  # RT60 about 0.8 s
    ir = (ir / np.sqrt(np.sum(ir**2))).astype("float32")
    wet = (dry + 0.5 * np.convolve(dry, ir)[: len(dry)]).astype("float32")
    tail_orig = fx.tail_level_db(wet, SR)
    tail_dry = fx.tail_level_db(dry, SR)
    assert tail_orig is not None and (tail_dry is None or tail_dry < tail_orig - 10)
    out, added = fx.match_space(dry, wet, SR)
    assert added
    tail_out = fx.tail_level_db(out, SR)
    assert tail_out is not None and abs(tail_out - tail_orig) < 4.0
    same, added_again = fx.match_space(wet, wet, SR)
    assert not added_again and np.array_equal(same, wet)  # already as wet: left alone


def test_remix_keeps_the_instrumentals_length_and_never_clips() -> None:
    instrumental = stereo(RNG.normal(0, 0.3, 5 * SR).astype("float32"))
    vocal = stereo(phrases(n=2, amp=0.6))[: 4 * SR]
    out = fx.remix(instrumental, vocal, SR, ceiling_db=-1.0)
    assert out.shape == instrumental.shape
    assert float(np.max(np.abs(out))) <= 10 ** (-1 / 20) + 1e-6


def test_the_whole_chain_reports_what_it_did() -> None:
    original = stereo(phrases())
    converted = phrases(amp=0.05)  # mono, quieter, like a converter's output
    instrumental = stereo(RNG.normal(0, 0.1, len(original)).astype("float32"))
    out, report = fx.finish(converted, original, instrumental, SR)
    assert out.shape == instrumental.shape
    for key in ("offset_ms", "gain_db", "eq", "breaths_softened_s", "space_added", "deess_db"):
        assert key in report
    assert report["gain_db"] == pytest.approx(12, abs=1.0)


# --- the checks that keep a bad conversion out of the song (owner's work order 2, item 3) ------


def good_case() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    original = stereo(phrases())
    instrumental = stereo(RNG.normal(0, 0.1, len(original)).astype("float32"))
    take = original + instrumental
    delay = int(0.03 * SR)
    converted = np.concatenate([np.zeros(delay, "float32"), phrases(amp=0.08)])[: len(original)]
    return converted, original, instrumental, take


def test_a_good_conversion_passes_the_checks() -> None:
    converted, original, instrumental, take = good_case()
    out, report = fx.finish(converted, original, instrumental, SR, take=take)
    assert report["problems"] == []
    assert report["offset_ms"] == pytest.approx(30, abs=2)
    assert abs(rms_db(out) - rms_db(take)) < 1.5  # as loud as the take it replaces


def test_a_silent_conversion_is_refused() -> None:
    _, original, instrumental, take = good_case()
    silent = np.zeros(len(original), "float32")
    _, report = fx.finish(silent, original, instrumental, SR, take=take)
    assert any("silent" in p for p in report["problems"])


def test_a_conversion_of_another_length_is_refused() -> None:
    _, original, instrumental, take = good_case()
    longer = phrases(on=1.26, off=0.63)  # 5% slower: the words would drift off the beat
    _, report = fx.finish(longer, original, instrumental, SR, take=take)
    assert any("longer" in p for p in report["problems"])


def test_a_conversion_out_of_time_is_refused() -> None:
    _, original, instrumental, take = good_case()
    late = np.concatenate([np.zeros(int(0.6 * SR), "float32"), phrases()])[: len(original)]
    _, report = fx.finish(late, original, instrumental, SR, take=take)
    assert any("timing" in p for p in report["problems"])


def test_broken_samples_are_refused_without_crashing() -> None:
    converted, original, instrumental, take = good_case()
    converted = converted.copy()
    converted[1000:1100] = np.nan
    out, report = fx.finish(converted, original, instrumental, SR, take=take)
    assert any("invalid" in p for p in report["problems"])
    assert np.isfinite(out).all()


def test_a_remix_much_quieter_than_the_take_is_refused() -> None:
    converted, original, _, _ = good_case()
    band = stereo(RNG.normal(0, 0.3, len(original)).astype("float32"))  # louder than the vocal
    take = original + band
    lost = np.zeros_like(original)  # the separator lost the instrumental
    _, report = fx.finish(converted, original, lost, SR, take=take)
    assert any("quieter" in p for p in report["problems"])


def test_the_disclosure_is_written_into_the_wav_file() -> None:
    import io

    import soundfile as sf

    buf = io.BytesIO()
    sf.write(buf, stereo(phrases(n=1)), SR, format="WAV", subtype="PCM_24")
    tagged = fx.tag_wav(buf.getvalue(), "Vocals: AI-converted. Music: AI-generated.")
    with sf.SoundFile(io.BytesIO(tagged)) as f:
        assert f.comment == "Vocals: AI-converted. Music: AI-generated."
        assert f.subtype == "PCM_24"
        again = f.read(dtype="float32")
    original, _ = sf.read(io.BytesIO(buf.getvalue()), dtype="float32")
    assert np.array_equal(again, original)  # the audio itself is untouched
