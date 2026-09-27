"""G4: task labels validation — shape, size and case-insensitive dedup."""

import pytest

from src.utils.validation import LABEL_MAX_LENGTH, LABELS_MAX_COUNT, ValidationError, validate_labels


def test_none_is_an_empty_list():
    assert validate_labels(None, "labels") == []


def test_a_plain_list_of_strings_is_returned_trimmed():
    assert validate_labels([" Bug ", "urgent"], "labels") == ["Bug", "urgent"]


def test_not_a_list_is_rejected():
    with pytest.raises(ValidationError):
        validate_labels("bug", "labels")


def test_a_non_string_item_is_rejected():
    with pytest.raises(ValidationError):
        validate_labels(["bug", 5], "labels")


def test_an_empty_or_whitespace_only_label_is_rejected():
    with pytest.raises(ValidationError):
        validate_labels(["bug", "   "], "labels")


def test_a_label_over_the_max_length_is_rejected():
    with pytest.raises(ValidationError):
        validate_labels(["a" * (LABEL_MAX_LENGTH + 1)], "labels")


def test_a_label_at_exactly_the_max_length_is_accepted():
    label = "a" * LABEL_MAX_LENGTH
    assert validate_labels([label], "labels") == [label]


def test_too_many_labels_is_rejected():
    with pytest.raises(ValidationError):
        validate_labels([f"l{i}" for i in range(LABELS_MAX_COUNT + 1)], "labels")


def test_exactly_the_max_count_is_accepted():
    labels = [f"l{i}" for i in range(LABELS_MAX_COUNT)]
    assert validate_labels(labels, "labels") == labels


def test_case_insensitive_duplicates_collapse_to_the_first_spelling():
    assert validate_labels(["Bug", "bug", "BUG", "feature"], "labels") == ["Bug", "feature"]
