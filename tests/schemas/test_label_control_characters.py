"""SA-27: a task label gets the same control-character check as every other text field."""

import pytest

from src.schemas import BodySchema, load_body
from src.schemas.fields import Labels
from src.utils.validation import ValidationError, validate_labels


class WithLabels(BodySchema):
    labels = Labels()


@pytest.mark.parametrize(
    "bad",
    ["a\x00b", "bug\x07", "\x1bred", "x\x7f", "tab\x0bvertical", "form\x0cfeed", "red\nblue", "red\tblue", "red\rblue"],
)
def test_a_label_with_a_control_character_is_refused(bad):
    with pytest.raises(ValidationError, match="labels must not contain control characters"):
        validate_labels(["fine", bad], "labels")


def test_the_check_runs_before_the_label_is_trimmed():
    """A NUL at the edge is still a NUL: strip() must not be what removes it."""
    with pytest.raises(ValidationError, match="control characters"):
        validate_labels(["\x00"], "labels")


@pytest.mark.parametrize("ok", ["naïve", "café", "日本語", "a b", "plain"])
def test_ordinary_unicode_and_spaces_are_allowed(ok):
    assert validate_labels([ok], "labels") == [ok]


def test_the_labels_field_refuses_one_too(app):
    with app.test_request_context(json={"labels": ["ok", "bad\x00"]}):
        with pytest.raises(ValidationError, match="control characters"):
            load_body(WithLabels)


def test_a_label_refuses_tab_newline_and_carriage_return_although_free_text_allows_them():
    """A label is a short tag: every C0 control character is refused, unlike a description."""
    from src.utils.validation import validate_text

    assert validate_text("line one\nline two", "description", 100) == "line one\nline two"
    for bad in ("red\nblue", "red\tblue", "red\rblue", "\x00"):
        with pytest.raises(ValidationError, match="control characters"):
            validate_labels([bad], "labels")
