import os

import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from src import create_app
from src.config import TestingConfig, parse_engine_options
from src.extensions import db

TEST_URL = os.environ.get("TEST_DATABASE_URL", "")
ON_POSTGRES = TEST_URL.startswith("postgresql")
needs_postgres = pytest.mark.skipif(not ON_POSTGRES, reason="needs a real PostgreSQL")
POOL_ENV = ("DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_POOL_TIMEOUT", "DB_POOL_RECYCLE", "DB_POOL_PRE_PING")
SERVER_URL = TEST_URL or "postgresql://u:p@localhost:5432/nexusdeploy_test"


@pytest.fixture(autouse=True)
def clean_pool_env(monkeypatch):
    for name in POOL_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def server_app(monkeypatch):
    """An app on a server-style URL (no connection is opened until first use)."""
    monkeypatch.setattr(TestingConfig, "SQLALCHEMY_DATABASE_URI", SERVER_URL)
    return create_app("testing")


def test_defaults():
    options, errors = parse_engine_options({})

    assert errors == []
    assert options == {
        "pool_size": 5,
        "max_overflow": 10,
        "pool_timeout": 30,
        "pool_recycle": 1800,
        "pool_pre_ping": True,
    }


def test_environment_overrides():
    env = {
        "DB_POOL_SIZE": "20",
        "DB_MAX_OVERFLOW": "0",
        "DB_POOL_TIMEOUT": "5",
        "DB_POOL_RECYCLE": "-1",
        "DB_POOL_PRE_PING": "false",
    }

    options, errors = parse_engine_options(env)

    assert errors == []
    assert options == {
        "pool_size": 20,
        "max_overflow": 0,
        "pool_timeout": 5,
        "pool_recycle": -1,
        "pool_pre_ping": False,
    }


@pytest.mark.parametrize("value,fragment", [("abc", "must be an integer"), ("0", "at least 1"), ("-3", "at least 1")])
def test_invalid_pool_size(value, fragment):
    _, errors = parse_engine_options({"DB_POOL_SIZE": value})

    assert len(errors) == 1 and "DB_POOL_SIZE" in errors[0] and fragment in errors[0]


def test_zero_overflow_is_allowed_but_negative_is_not():
    assert parse_engine_options({"DB_MAX_OVERFLOW": "0"})[1] == []
    assert "DB_MAX_OVERFLOW" in parse_engine_options({"DB_MAX_OVERFLOW": "-1"})[1][0]


def test_invalid_pre_ping():
    assert "DB_POOL_PRE_PING" in parse_engine_options({"DB_POOL_PRE_PING": "maybe"})[1][0]


def test_server_database_gets_the_default_options(server_app):
    with server_app.app_context():
        assert db.engine.pool.size() == 5
        assert db.engine.pool._pre_ping is True
        db.engine.dispose()


def test_env_reaches_the_live_engine(monkeypatch, server_app):
    monkeypatch.setenv("DB_POOL_SIZE", "7")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "3")

    app = create_app("testing")

    with app.app_context():
        assert db.engine.pool.size() == 7
        assert db.engine.pool._max_overflow == 3
        db.engine.dispose()


def test_invalid_values_fail_startup_all_at_once(monkeypatch, server_app):
    monkeypatch.setenv("DB_POOL_SIZE", "0")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "soon")

    with pytest.raises(RuntimeError) as exc:
        create_app("testing")

    assert "DB_POOL_SIZE" in str(exc.value) and "DB_POOL_TIMEOUT" in str(exc.value)


@pytest.mark.skipif(ON_POSTGRES, reason="suite is running on Postgres")
def test_sqlite_is_left_alone():
    app = create_app("testing")

    assert "pool_size" not in app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {})


@needs_postgres
def test_pre_ping_survives_a_server_side_connection_kill(server_app):
    """A database restart or an idle-timeout kills pooled connections; without a
    ping the next request fails on the dead connection."""
    with server_app.app_context():
        pid = db.session.execute(text("SELECT pg_backend_pid()")).scalar()
        db.session.remove()  # back to the pool, still open

        admin = psycopg2.connect(make_url(TEST_URL).set(drivername="postgresql").render_as_string(hide_password=False))
        admin.autocommit = True
        admin.cursor().execute("SELECT pg_terminate_backend(%s)", (pid,))
        admin.close()

        assert db.session.execute(text("SELECT 1")).scalar() == 1
        db.session.remove()
        db.engine.dispose()
