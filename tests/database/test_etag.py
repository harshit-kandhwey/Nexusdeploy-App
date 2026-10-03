"""G6: the ETag/If-Match helper itself."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from src.utils.etag import compute_etag, if_match_mismatch


def _entity(entity_id=1, updated="2026-01-01T00:00:00+00:00"):
    return SimpleNamespace(id=entity_id, updated_at=SimpleNamespace(isoformat=lambda: updated))


def test_etag_is_a_strong_quoted_tag():
    tag = compute_etag(_entity())
    assert not tag.startswith("W/") and tag.startswith('"') and tag.endswith('"')


def test_etag_changes_when_updated_at_changes():
    assert compute_etag(_entity(updated="2026-01-01T00:00:00+00:00")) != compute_etag(
        _entity(updated="2026-01-02T00:00:00+00:00")
    )


def test_etag_changes_when_id_changes():
    assert compute_etag(_entity(entity_id=1)) != compute_etag(_entity(entity_id=2))


def test_etag_is_stable_for_the_same_entity():
    entity = _entity()
    assert compute_etag(entity) == compute_etag(entity)


def test_no_if_match_header_is_never_a_mismatch():
    request = MagicMock()
    request.headers.get.return_value = None
    assert if_match_mismatch(request, _entity()) is False


def test_matching_if_match_is_not_a_mismatch():
    entity = _entity()
    request = MagicMock()
    request.headers.get.return_value = compute_etag(entity)
    assert if_match_mismatch(request, entity) is False


def test_stale_if_match_is_a_mismatch():
    entity = _entity()
    request = MagicMock()
    request.headers.get.return_value = '"stale-value-not-the-real-etag"'
    assert if_match_mismatch(request, entity) is True


def test_wildcard_if_match_is_not_a_mismatch():
    request = MagicMock()
    request.headers.get.return_value = "*"
    assert if_match_mismatch(request, _entity()) is False


def test_list_containing_the_current_tag_is_not_a_mismatch():
    entity = _entity()
    request = MagicMock()
    request.headers.get.return_value = f'"stale", {compute_etag(entity)}'
    assert if_match_mismatch(request, entity) is False


def test_list_without_the_current_tag_is_a_mismatch():
    request = MagicMock()
    request.headers.get.return_value = '"a", "b"'
    assert if_match_mismatch(request, _entity()) is True


def test_weak_tag_never_matches_a_strong_current_tag():
    entity = _entity()
    request = MagicMock()
    request.headers.get.return_value = "W/" + compute_etag(entity)
    assert if_match_mismatch(request, entity) is True


def test_empty_if_match_is_a_mismatch_not_an_absent_precondition():
    # Regression: an empty If-Match header was treated as absent, so the write went through unchecked.
    request = MagicMock()
    request.headers.get.return_value = ""
    assert if_match_mismatch(request, _entity()) is True
