import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from conftest import reset_schema
from flask_migrate import downgrade, upgrade
from sqlalchemy import inspect, text

from src import create_app
from src.extensions import db

INITIAL_REVISION = "7f46ffc9b095"


@pytest.fixture
def migration_app():
    """App on an empty schema: migrations, not create_all(), build the tables."""
    app = create_app("testing")
    with app.app_context():
        reset_schema()
        yield app
        reset_schema()
        db.engine.dispose()


def _tables():
    return set(inspect(db.engine).get_table_names())


def _current_revision():
    with db.engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def _script():
    from flask import current_app

    return ScriptDirectory(current_app.extensions["migrate"].directory)


def test_history_has_a_single_head(migration_app):
    assert len(_script().get_heads()) == 1


def test_upgrade_from_empty_reaches_head(migration_app):
    upgrade()

    assert _current_revision() == _script().get_current_head()
    assert {"users", "teams", "projects", "tasks", "comments", "audit_logs"} <= _tables()


def test_upgrade_keeps_existing_rows_and_backfills_token_version(migration_app):
    """A database one revision behind, holding a user, must upgrade in place."""
    upgrade(revision=INITIAL_REVISION)
    assert "token_version" not in {c["name"] for c in inspect(db.engine).get_columns("users")}
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (email, username, password_hash, full_name, role, is_active, created_at, updated_at)"
                " VALUES ('old@example.com', 'olduser', 'x', 'Old User', 'developer', :active, :now, :now)"
            ),
            {"active": True, "now": "2026-01-01 00:00:00"},
        )

    upgrade()

    with db.engine.connect() as conn:
        row = conn.execute(text("SELECT username, token_version FROM users")).one()
    assert row.username == "olduser"
    assert row.token_version == 0


def test_downgrade_to_base_removes_every_table(migration_app):
    upgrade()

    downgrade(revision="base")

    assert _tables() - {"alembic_version"} == set()


def test_downgrade_one_step_then_upgrade_again(migration_app):
    upgrade()

    head = _script().get_current_head()
    downgrade(revision="-1")
    assert _current_revision() == _script().get_revision(head).down_revision
    upgrade()

    assert _current_revision() == _script().get_current_head()


def test_models_match_migrations(migration_app):
    """Fails when a model changes without a migration (run `flask db migrate`)."""
    upgrade()

    with db.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), db.metadata)

    assert diff == []


API_KEYS_BEFORE_EXPIRY = "4ee6a65c260c"


def test_upgrade_gives_existing_api_keys_an_expiry_and_their_owners_token_version(migration_app):
    """Live keys get 90 days and their owner's token version; a revoked key keeps no expiry."""
    upgrade(revision=API_KEYS_BEFORE_EXPIRY)
    columns = {c["name"] for c in inspect(db.engine).get_columns("api_keys")}
    assert not {"expires_at", "owner_token_version"} & columns
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (email, username, password_hash, full_name, role, is_active, token_version,"
                " created_at, updated_at) VALUES ('k@example.com', 'keyuser', 'x', 'K', 'developer', :active, 3,"
                " :now, :now)"
            ),
            {"active": True, "now": "2026-01-01 00:00:00"},
        )
        user_id = conn.execute(text("SELECT id FROM users")).scalar_one()
        for name, key_hash, revoked in (("live", "a" * 64, None), ("revoked", "b" * 64, "2026-02-01 00:00:00")):
            conn.execute(
                text(
                    "INSERT INTO api_keys (user_id, name, key_hash, scope, created_at, revoked_at)"
                    " VALUES (:uid, :name, :hash, 'read', :now, :revoked)"
                ),
                {"uid": user_id, "name": name, "hash": key_hash, "now": "2026-01-01 00:00:00", "revoked": revoked},
            )

    upgrade()

    with db.engine.connect() as conn:
        rows = {r.name: r for r in conn.execute(text("SELECT name, expires_at, owner_token_version FROM api_keys"))}
    assert rows["live"].expires_at is not None
    assert rows["revoked"].expires_at is None
    assert rows["live"].owner_token_version == rows["revoked"].owner_token_version == 3
