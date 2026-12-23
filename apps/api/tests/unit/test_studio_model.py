"""The Studio project document (D-118): validation, clamping, ids."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from omu.studio.model import EFFECT_PARAMS, Clip, Effect, ProjectDoc, Track

A = uuid.uuid4()


def clip(cid: str = "c1", **kw: object) -> Clip:
    return Clip.model_validate({"id": cid, "asset_id": A, "start": 0, "duration": 4, **kw})


def test_a_minimal_document_round_trips() -> None:
    doc = ProjectDoc(tracks=[Track(id="t1", name="Vocals", clips=[clip()])])
    again = ProjectDoc.model_validate(doc.model_dump(mode="json"))
    assert again == doc and again.schema_version == 1 and again.asset_ids() == {A}
    assert again.end_s() == 4


def test_effect_parameters_are_clamped_and_unknown_ones_dropped() -> None:
    fx = Effect(id="e", type="compressor", params={"ratio": 99, "threshold_db": -200, "bogus": 1})
    assert fx.params["ratio"] == 20 and fx.params["threshold_db"] == -60
    assert "bogus" not in fx.params and set(fx.params) == set(EFFECT_PARAMS["compressor"])


def test_fades_longer_than_the_clip_shrink_to_fit() -> None:
    c = clip(fade_in=3, fade_out=3)
    assert c.fade_in + c.fade_out == pytest.approx(4)


def test_an_active_version_that_does_not_exist_falls_back_to_the_original() -> None:
    assert clip(active_version="nope").active_version is None


def test_duplicate_ids_and_unknown_fields_are_refused() -> None:
    with pytest.raises(ValidationError):
        ProjectDoc(tracks=[Track(id="t", name="A"), Track(id="t", name="B")])
    with pytest.raises(ValidationError):
        ProjectDoc(tracks=[Track(id="t", name="A", clips=[clip("x"), clip("x")])])
    with pytest.raises(ValidationError):
        ProjectDoc.model_validate({"tracks": [], "surprise": 1})


@pytest.mark.parametrize(
    "bad",
    [{"start": -1}, {"duration": 0}, {"gain_db": 40}, {"start": 99_999}],
)
def test_clip_values_out_of_range_are_refused(bad: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        clip(**bad)


def test_a_blank_track_name_is_refused() -> None:
    with pytest.raises(ValidationError):
        Track(id="t", name="   ")
