from unittest.mock import patch

import pytest
from conftest import reset_schema
from flask_migrate import upgrade
from sqlalchemy import text

from src import create_app
from src.extensions import db

INITIAL_REVISION = "7f46ffc9b095"


@pytest.fixture
def migrated_app():
    """App whose schema was built by the migrations, so alembic_version is at head."""
    app = create_app("testing")
    with app.app_context():
        reset_schema()
        upgrade()
        yield app
        reset_schema()
        db.engine.dispose()


def _ready(app, redis_ok=True):
    # These tests are about what each probe reports; the reuse window has its own tests (test_ready_cache.py).
    app.extensions.pop("ready_cache", None)
    with patch("src.extensions.redis_client") as mock_redis:
        if not redis_ok:
            mock_redis.ping.side_effect = Exception("connection refused")
        return app.test_client().get("/ready")


def test_live_needs_no_dependency(client):
    with (
        patch("src.extensions.redis_client") as mock_redis,
        patch.object(db.session, "execute", side_effect=Exception("database down")),
    ):
        mock_redis.ping.side_effect = Exception("redis down")
        response = client.get("/live")

    assert response.status_code == 200
    assert response.json == {"alive": True}


def test_ready_when_everything_is_up(migrated_app):
    response = _ready(migrated_app)

    assert response.status_code == 200
    assert response.json == {"ready": True, "database": "healthy", "redis": "healthy", "migrations": "at_head"}


def test_not_ready_when_redis_is_down(migrated_app):
    response = _ready(migrated_app, redis_ok=False)

    assert response.status_code == 503
    assert response.json["ready"] is False
    assert response.json["redis"] == "unhealthy"
    assert response.json["database"] == "healthy"


def test_not_ready_when_database_is_down(migrated_app):
    with patch.object(db.session, "execute", side_effect=Exception("database down")):
        response = _ready(migrated_app)

    assert response.status_code == 503
    assert response.json["database"] == "unhealthy"
    assert response.json["migrations"] == "unknown"


def test_not_ready_before_migrations_have_run(app):
    """The default fixture builds tables with create_all, so no revision is recorded."""
    response = _ready(app)

    assert response.status_code == 503
    assert response.json["migrations"] == "behind"


def test_not_ready_when_behind_head(migrated_app):
    from flask_migrate import downgrade

    downgrade(revision="-1")
    response = _ready(migrated_app)

    assert response.status_code == 503
    assert response.json["migrations"] == "behind"


def test_ready_when_the_database_is_ahead_of_this_build(migrated_app):
    """A rollback to an older image finds a newer revision: expand-only, so still ready."""
    db.session.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    db.session.commit()

    response = _ready(migrated_app)

    assert response.status_code == 200
    assert response.json["migrations"] == "ahead"


def test_unreadable_migration_scripts_are_not_ready(migrated_app):
    with (
        patch("src.runtime.readiness._script_directory", side_effect=Exception("no scripts")),
        patch.dict("src.runtime.readiness._head", {}, clear=True),
    ):
        response = _ready(migrated_app)

    assert response.status_code == 503
    assert response.json["migrations"] == "unknown"


def test_ready_does_not_depend_on_the_working_directory(migrated_app, monkeypatch, tmp_path):
    """The api image runs gunicorn with --chdir src, so a relative migrations path is not found."""
    monkeypatch.chdir(tmp_path)

    with patch.dict("src.runtime.readiness._head", {}, clear=True):
        response = _ready(migrated_app)

    assert response.status_code == 200
    assert response.json["migrations"] == "at_head"


def test_the_ahead_warning_is_logged_once_per_revision_not_on_every_probe(migrated_app, caplog, monkeypatch):
    from src.runtime import readiness

    monkeypatch.setattr(readiness, "_ahead_warned", set())
    db.session.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    db.session.commit()

    with caplog.at_level("WARNING"):
        for _ in range(4):
            assert _ready(migrated_app).json["migrations"] == "ahead"
    assert caplog.text.count("which this build does not ship") == 1

    # A different unknown revision (another rollback) is news again.
    db.session.execute(text("UPDATE alembic_version SET version_num = 'eeeeeeeeeeee'"))
    db.session.commit()
    with caplog.at_level("WARNING"):
        _ready(migrated_app)
        _ready(migrated_app)
    assert caplog.text.count("which this build does not ship") == 2
