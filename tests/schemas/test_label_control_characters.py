"""SA-27: a task label gets the same control-character check as every other text field."""

import pytest

from src.schemas import BodySchema, load_body
from src.schemas.fields import Labels
from src.utils.validation import ValidationError, validate_labels


class WithLabels(BodySchema):
    labels = Labels()


@pytest.mark.parametrize("bad", ["a\x00b", "bug\x07", "\x1bred", "x\x7f", "tab\x0bvertical", "form\x0cfeed"])
def test_a_label_with_a_control_character_is_refused(bad):
    with pytest.raises(ValidationError, match="labels must not contain control characters"):
        validate_labels(["fine", bad], "labels")


def test_the_check_runs_before_the_label_is_trimmed():
    """A NUL at the edge is still a NUL: strip() must not be what removes it."""
    with pytest.raises(ValidationError, match="control characters"):
        validate_labels(["\x00"], "labels")


@pytest.mark.parametrize("ok", ["tab\there", "new\nline", "naïve", "日本語", "plain"])
def test_tab_newline_and_ordinary_unicode_are_allowed_like_in_other_text(ok):
    assert validate_labels([ok], "labels") == [ok]


def test_the_labels_field_refuses_one_too(app):
    with app.test_request_context(json={"labels": ["ok", "bad\x00"]}):
        with pytest.raises(ValidationError, match="control characters"):
            load_body(WithLabels)
