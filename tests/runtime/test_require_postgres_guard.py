"""CI must run the PostgreSQL-only tests, not skip them: REQUIRE_POSTGRES_TESTS=1 makes a missing one an error."""

import conftest
import pytest


def test_without_the_variable_nothing_is_required(monkeypatch):
    monkeypatch.delenv("REQUIRE_POSTGRES_TESTS", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)

    assert conftest.pytest_sessionstart(None) is None


@pytest.mark.parametrize("value", ["1", "true", "TRUE"])
@pytest.mark.parametrize("url", [None, "", "sqlite:///:memory:", "mysql://u:p@h/test"])
def test_the_variable_without_a_postgresql_url_refuses_to_start(monkeypatch, value, url):
    monkeypatch.setenv("REQUIRE_POSTGRES_TESTS", value)
    if url is None:
        monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("TEST_DATABASE_URL", url)

    with pytest.raises(pytest.UsageError, match="PostgreSQL"):
        conftest.pytest_sessionstart(None)


def test_the_variable_with_a_postgresql_url_starts(monkeypatch):
    monkeypatch.setenv("REQUIRE_POSTGRES_TESTS", "1")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/nexusdeploy_test")

    assert conftest.pytest_sessionstart(None) is None
