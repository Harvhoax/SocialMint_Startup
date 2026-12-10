import pytest
from pydantic import ValidationError

from mintflow.editplan import EditPlan


def plan(**overrides):
    data = {
        "clips": [
            {"asset": 1, "in_s": 0, "out_s": 2, "role": "hook"},
            {"asset": 2, "in_s": 1, "out_s": 5, "speed": 2.0},
        ],
        "captions": [{"start_s": 0.2, "end_s": 1.5, "text": "ekdum fresh cold coffee"}],
    }
    data.update(overrides)
    return data


def test_valid_plan_duration_accounts_for_speed():
    p = EditPlan.model_validate(plan())
    assert p.duration_s == pytest.approx(4.0)


def test_first_clip_must_be_hook():
    with pytest.raises(ValidationError, match="hook"):
        EditPlan.model_validate(plan(clips=[{"asset": 1, "in_s": 0, "out_s": 2}]))


def test_clip_out_before_in_rejected():
    with pytest.raises(ValidationError):
        EditPlan.model_validate(plan(clips=[{"asset": 1, "in_s": 3, "out_s": 2, "role": "hook"}]))


def test_caption_past_end_rejected():
    with pytest.raises(ValidationError, match="ends after"):
        EditPlan.model_validate(plan(captions=[{"start_s": 3, "end_s": 9, "text": "late"}]))
