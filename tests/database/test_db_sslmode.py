"""
K2: DB_SSLMODE. The privileged connection init_db opens no longer hardcodes sslmode=require.
"""

from unittest.mock import patch

import pytest

from src.cli.init_db import _get_master_conn
from src.config.db import SSL_MODES, resolve_sslmode

URL = "postgresql://app:pw@db.internal:5432/nexus"


def test_the_default_is_require_as_it_always_was():
    assert resolve_sslmode({}, URL) == ("require", None)
    assert resolve_sslmode({"DB_SSLMODE": "  "}, None) == ("require", None)


@pytest.mark.parametrize("mode", SSL_MODES)
def test_every_libpq_mode_is_accepted(mode):
    assert resolve_sslmode({"DB_SSLMODE": mode.upper()}, URL) == (mode, None)


def test_the_database_url_parameter_is_used_when_the_variable_is_unset():
    assert resolve_sslmode({}, URL + "?sslmode=disable") == ("disable", None)


def test_the_variable_wins_over_the_url():
    assert resolve_sslmode({"DB_SSLMODE": "verify-full"}, URL + "?sslmode=disable") == ("verify-full", None)


def test_an_invalid_value_is_reported_with_its_source():
    mode, error = resolve_sslmode({"DB_SSLMODE": "tls"}, URL)
    assert mode is None and "DB_SSLMODE" in error and "'tls'" in error

    mode, error = resolve_sslmode({}, URL + "?sslmode=bogus")
    assert mode is None and "sslmode parameter of DATABASE_URL" in error


@pytest.fixture
def master_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("DB_MASTER_USER", "master")
    monkeypatch.setenv("DB_MASTER_PASSWORD", "pw")
    monkeypatch.delenv("DB_SSLMODE", raising=False)


def _sslmode_used():
    with patch("src.cli.init_db.psycopg2.connect") as connect:
        _get_master_conn()
    return connect.call_args.kwargs["sslmode"]


def test_the_master_connection_still_requires_tls_by_default(master_env):
    assert _sslmode_used() == "require"


def test_the_master_connection_uses_the_configured_mode(master_env, monkeypatch):
    # An unset ENV means production, which refuses disable; a development deployment may still choose it.
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("DB_SSLMODE", "disable")

    assert _sslmode_used() == "disable"


@pytest.mark.parametrize("mode", ["disable", "allow"])
def test_production_refuses_a_connection_without_tls_before_connecting(master_env, monkeypatch, mode):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("DB_SSLMODE", mode)

    with patch("src.cli.init_db.psycopg2.connect") as connect, pytest.raises(RuntimeError, match="in production"):
        _get_master_conn()

    connect.assert_not_called()


def test_an_unset_env_counts_as_production_for_the_tls_rule(master_env, monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.setenv("DATABASE_URL", URL + "?sslmode=allow")

    with patch("src.cli.init_db.psycopg2.connect"), pytest.raises(RuntimeError, match="in production"):
        _get_master_conn()


def test_the_master_connection_follows_the_url_parameter(master_env, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL + "?sslmode=prefer")

    assert _sslmode_used() == "prefer"


def test_an_invalid_mode_stops_before_any_connection(master_env, monkeypatch):
    monkeypatch.setenv("DB_SSLMODE", "tls")

    with patch("src.cli.init_db.psycopg2.connect") as connect, pytest.raises(RuntimeError, match="DB_SSLMODE"):
        _get_master_conn()

    connect.assert_not_called()
