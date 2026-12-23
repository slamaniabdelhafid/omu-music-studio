"""The Studio render (D-118): a known arrangement comes out with the right length, positions and
levels; mute/solo, pan, fades, the processed-version crossfade and the master limiter behave."""

from __future__ import annotations

import uuid

import numpy as np
import pytest

from omu.providers.dsp import Audio
from omu.studio.model import Clip, Effect, Master, ProcessedVersion, ProjectDoc, Track
from omu.studio.render import (
    audible,
    load_sources,
    pan_stereo,
    render_mix,
    render_track,
    to_rate,
)

SR = 44_100
A, B, P = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def dc(level: float, seconds: float, rate: int = SR, channels: int = 1) -> Audio:
    """A constant signal: every sample's value is known, so levels can be checked exactly."""
    return Audio(np.full((int(seconds * rate), channels), level, dtype=np.float32), rate)


def doc(*tracks: Track, limiter: bool = False) -> ProjectDoc:
    return ProjectDoc(sample_rate=SR, tracks=list(tracks), master=Master(limiter=limiter))


def c(cid: str, asset: uuid.UUID, start: float, dur: float, **kw: object) -> Clip:
    return Clip.model_validate(
        {"id": cid, "asset_id": asset, "start": start, "duration": dur, **kw}
    )


def at(x: np.ndarray, t: float) -> np.ndarray:
    return x[int(t * SR)]


def test_a_known_arrangement_has_the_right_length_positions_and_levels() -> None:
    sources = load_sources(doc(), {A: dc(0.5, 10), B: dc(0.25, 10)})
    d = doc(
        Track(id="t1", name="Beat", clips=[c("a", A, 0, 2)]),
        # B starts at 3 s and is taken from 1 s into its source, for 2 s; -6.02 dB of clip gain.
        Track(id="t2", name="Voice", clips=[c("b", B, 3, 2, offset=1, gain_db=-6.0206)]),
    )
    mix = render_mix(d, sources)
    assert mix.shape == (5 * SR, 2)  # ends where the last clip ends: 3 + 2 s
    assert at(mix, 1.0) == pytest.approx([0.5, 0.5], abs=1e-4)  # only A
    assert at(mix, 2.5) == pytest.approx([0.0, 0.0], abs=1e-6)  # the gap
    assert at(mix, 4.0) == pytest.approx([0.125, 0.125], abs=1e-4)  # B at half level


def test_overlapping_clips_sum_not_concatenate() -> None:
    sources = load_sources(doc(), {A: dc(0.2, 5), B: dc(0.3, 5)})
    d = doc(Track(id="t", name="T", clips=[c("a", A, 0, 3), c("b", B, 2, 2)]))
    mix = render_mix(d, sources)
    assert at(mix, 1.0)[0] == pytest.approx(0.2, abs=1e-4)
    assert at(mix, 2.5)[0] == pytest.approx(0.5, abs=1e-4)  # both play together
    assert mix.shape[0] == 4 * SR


def test_fades_ramp_linearly() -> None:
    sources = load_sources(doc(), {A: dc(1.0, 4)})
    t = Track(id="t", name="T", clips=[c("a", A, 0, 4, fade_in=1, fade_out=1)])
    out = render_track(t, sources, SR, 4 * SR)
    assert out[0, 0] == pytest.approx(0, abs=1e-6)
    assert at(out, 0.5)[0] == pytest.approx(0.5, abs=1e-3)
    assert at(out, 2.0)[0] == pytest.approx(1.0, abs=1e-6)
    assert at(out, 3.5)[0] == pytest.approx(0.5, abs=1e-3)


def test_track_volume_and_mute_and_solo() -> None:
    sources = load_sources(doc(), {A: dc(0.5, 2), B: dc(0.5, 2)})
    one = Track(id="1", name="One", volume_db=-6.0206, clips=[c("a", A, 0, 2)])
    two = Track(id="2", name="Two", clips=[c("b", B, 0, 2)])
    assert at(render_mix(doc(one, two), sources), 1)[0] == pytest.approx(0.75, abs=1e-3)
    muted = doc(one, two.model_copy(update={"mute": True}))
    assert at(render_mix(muted, sources), 1)[0] == pytest.approx(0.25, abs=1e-3)
    solo = doc(one, two.model_copy(update={"solo": True}))
    assert [t.id for t in audible(solo)] == ["2"]
    assert at(render_mix(solo, sources), 1)[0] == pytest.approx(0.5, abs=1e-3)


def test_pan_follows_web_audio_stereo_panner() -> None:
    x = np.tile(np.array([[0.4, 0.2]], dtype=np.float32), (10, 1))
    assert pan_stereo(x, 0)[0] == pytest.approx([0.4, 0.2])  # unity at the centre
    hard_left = pan_stereo(x, -1)[0]
    assert hard_left == pytest.approx([0.6, 0.0], abs=1e-6)  # right folds into left
    hard_right = pan_stereo(x, 1)[0]
    assert hard_right == pytest.approx([0.0, 0.6], abs=1e-6)


def test_the_processed_version_crossfades_by_intensity() -> None:
    sources = load_sources(doc(), {A: dc(0.2, 2), P: dc(0.6, 2)})
    v = ProcessedVersion(id="v1", asset_id=P, operation="enhance", label="Enhance (DSP)")
    base = c("a", A, 0, 2, versions=[v.model_dump()], active_version="v1", intensity=0.5)
    out = render_track(Track(id="t", name="T", clips=[base]), sources, SR, 2 * SR)
    assert at(out, 1)[0] == pytest.approx(0.4, abs=1e-4)  # halfway between 0.2 and 0.6
    original = base.model_copy(update={"active_version": None})
    out = render_track(Track(id="t", name="T", clips=[original]), sources, SR, 2 * SR)
    assert at(out, 1)[0] == pytest.approx(0.2, abs=1e-4)


def test_sources_are_resampled_and_mono_becomes_stereo() -> None:
    x = to_rate(dc(0.3, 1, rate=48_000), SR)
    assert x.shape == (SR, 2)
    assert x[SR // 2] == pytest.approx([0.3, 0.3], abs=1e-3)


def test_the_master_limiter_holds_the_ceiling() -> None:
    sources = load_sources(doc(), {A: dc(0.9, 3), B: dc(0.9, 3)})
    loud = doc(
        Track(id="1", name="1", clips=[c("a", A, 0, 3)]),
        Track(id="2", name="2", clips=[c("b", B, 0, 3)]),
        limiter=True,
    )
    mix = render_mix(loud, sources)
    assert float(np.max(np.abs(mix))) <= 10 ** (-1 / 20) + 0.02  # the default ceiling, -1 dBFS


def test_the_limiters_leave_audio_under_the_ceiling_untouched() -> None:
    """The browser's limiter is unity gain below its ceiling; the export's must be too, or the
    export would be louder than the playback."""
    from omu.studio.render import peak_limit

    t = np.arange(SR) / SR
    quiet = np.stack([np.sin(2 * np.pi * 220 * t) * 0.3] * 2, axis=1).astype(np.float32)
    assert np.allclose(peak_limit(quiet, SR, -1.0), quiet)
    loud = quiet * 4
    out = peak_limit(loud, SR, -1.0)
    assert float(np.max(np.abs(out))) <= 10 ** (-1 / 20) + 1e-6
    assert float(np.max(np.abs(out[SR // 2 : SR // 2 + 2000]))) > 0.85  # turned down, not muted


def test_effects_change_the_sound_and_disabled_ones_do_not() -> None:
    rng = np.random.default_rng(1)
    noise = Audio((rng.standard_normal((2 * SR, 1)) * 0.1).astype(np.float32), SR)
    sources = load_sources(doc(), {A: noise})
    plain = Track(id="t", name="T", clips=[c("a", A, 0, 2)])
    dry = render_track(plain, sources, SR, 2 * SR)
    for fx in (
        Effect(id="e", type="eq", params={"high_gain_db": -12}),
        Effect(id="r", type="reverb", params={"dry_wet": 0.6, "amount": 0.8}),
        Effect(id="d", type="delay", params={"dry_wet": 0.5}),
        Effect(id="s", type="deesser", params={"amount_db": 12, "frequency_hz": 5000}),
        Effect(id="g", type="gate", params={"threshold_db": -10}),
    ):
        wet = render_track(plain.model_copy(update={"effects": [fx]}), sources, SR, 2 * SR)
        assert not np.allclose(wet, dry), fx.type
        off = fx.model_copy(update={"enabled": False})
        same = render_track(plain.model_copy(update={"effects": [off]}), sources, SR, 2 * SR)
        assert np.allclose(same, dry), fx.type


def test_a_reverb_tail_rings_out_after_the_last_clip_and_silence_is_trimmed() -> None:
    sources = load_sources(doc(), {A: dc(0.5, 1)})
    dry = doc(Track(id="t", name="T", clips=[c("a", A, 0, 1)]))
    assert render_mix(dry, sources).shape[0] == SR  # no effect: exactly the clip's end
    wet = doc(
        Track(
            id="t",
            name="T",
            clips=[c("a", A, 0, 1)],
            effects=[Effect(id="r", type="reverb", params={"dry_wet": 0.8, "amount": 1.0})],
        )
    )
    out = render_mix(wet, sources)
    assert SR < out.shape[0] <= 5 * SR  # the tail, then silence cut
    assert float(np.max(np.abs(out[SR:]))) > 1e-3


def test_an_eq_low_cut_renders_and_cuts_the_lows() -> None:
    """Every EQ setting must render (a low cut once crashed the export)."""
    t = np.arange(2 * SR) / SR
    low = Audio(np.stack([np.sin(2 * np.pi * 40 * t) * 0.5] * 2, axis=1).astype(np.float32), SR)
    sources = load_sources(doc(), {A: low})
    fx = Effect(id="e", type="eq", params={"low_cut_hz": 120})
    track = Track(id="t", name="T", clips=[c("a", A, 0, 2)], effects=[fx])
    out = render_track(track, sources, SR, 2 * SR)
    # 40 Hz under a 120 Hz low cut: >14 dB down. The steady tone only: the clip's 5 ms de-click
    # fade-out (D-176) at its very end has energy above 120 Hz.
    steady = out[SR : 2 * SR - SR // 20]
    assert float(np.max(np.abs(steady))) < 0.5 * 0.2
    mix = render_mix(doc(track), sources)
    assert mix.shape[0] == 2 * SR


def test_a_clip_without_fades_still_starts_and_ends_at_zero() -> None:
    """A clip with fade 0 that starts or ends mid-waveform clicked (owner's takes 4 and 5,
    2026-12-17, D-176): every edge gets a DECLICK_S ramp, the same as the browser's."""
    from omu.studio.render import DECLICK_S

    sources = load_sources(doc(), {A: dc(1.0, 4)})
    t = Track(id="t", name="T", clips=[c("a", A, 0, 2)])  # fade_in = fade_out = 0
    out = render_track(t, sources, SR, 4 * SR)
    assert DECLICK_S == pytest.approx(0.005)
    assert out[0, 0] == pytest.approx(0, abs=1e-6)
    assert at(out, DECLICK_S / 2)[0] == pytest.approx(0.5, abs=0.02)
    assert at(out, 0.1)[0] == pytest.approx(1.0, abs=1e-6)
    assert abs(out[2 * SR - 1, 0]) < 0.01  # the last sample of the clip
    assert at(out, 2 - DECLICK_S / 2)[0] == pytest.approx(0.5, abs=0.02)


def test_a_longer_fade_is_kept_as_it_is() -> None:
    sources = load_sources(doc(), {A: dc(1.0, 4)})
    t = Track(id="t", name="T", clips=[c("a", A, 0, 4, fade_in=1, fade_out=0)])
    out = render_track(t, sources, SR, 4 * SR)
    assert at(out, 0.5)[0] == pytest.approx(0.5, abs=1e-3)
    assert at(out, 3.0)[0] == pytest.approx(1.0, abs=1e-6)
