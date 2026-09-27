"""G1: the search service picks Postgres full-text search or a portable ILIKE fallback by dialect."""

from src.services.search import _is_postgres, _project_matches, _task_matches


def test_is_postgres():
    assert _is_postgres("postgresql") is True
    assert _is_postgres("sqlite") is False


def test_task_matches_uses_full_text_search_on_postgres():
    assert "to_tsvector" in str(_task_matches("urgent", dialect_name="postgresql"))


def test_task_matches_uses_ilike_elsewhere():
    compiled = str(_task_matches("urgent", dialect_name="sqlite"))
    assert "to_tsvector" not in compiled
    assert "like" in compiled.lower()


def test_project_matches_uses_full_text_search_on_postgres():
    assert "to_tsvector" in str(_project_matches("urgent", dialect_name="postgresql"))


def test_project_matches_uses_ilike_elsewhere():
    compiled = str(_project_matches("urgent", dialect_name="sqlite"))
    assert "to_tsvector" not in compiled
    assert "like" in compiled.lower()
