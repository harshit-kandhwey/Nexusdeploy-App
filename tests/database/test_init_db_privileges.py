"""The app database role is least-privilege: no CREATE on schema public, no ownership of the tables.

init_db runs the migrations as the master user (DB_MASTER_USER), creates the app role without its password in
a logged statement, and hands any table the app role owned (an earlier deployment) to the master user.
The first group checks the statements with a mocked cursor; the second runs init_db against a real PostgreSQL.
"""

import os
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

import psycopg2
import pytest
from flask import current_app
from psycopg2 import errors
from sqlalchemy.engine import make_url

from src import create_app
from src.cli.init_db import create_app_user, create_schema, master_database_url

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_URL = os.environ.get("TEST_DATABASE_URL", "")
needs_postgres = pytest.mark.skipif(
    not TEST_URL.startswith("postgresql"), reason="needs a real PostgreSQL (set TEST_DATABASE_URL)"
)


# ── the statements (mocked cursor) ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def master_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nexusapp:apppw@db.internal:5432/nexusdeploy")
    monkeypatch.setenv("DB_MASTER_USER", "nexusadmin")
    monkeypatch.setenv("DB_MASTER_PASSWORD", "masterpw")
    monkeypatch.setenv("DB_APP_USER", "nexusapp")
    monkeypatch.setenv("DB_APP_PASSWORD", "apppw")
    monkeypatch.setenv("DB_SSLMODE", "require")
    monkeypatch.setenv("ENV", "development")


def _run_create(role_exists, set_error=None):
    cursor = MagicMock()
    owned = [("users", "r")]
    # the role-exists check, then what the master user holds of the app role (its privileges: no GRANT needed)
    cursor.fetchone.side_effect = [(1,) if role_exists else None, (True, False)]
    cursor.fetchall.return_value = owned
    if set_error is not None:

        def execute(query, *args):
            if "log_statement" in str(query):
                raise set_error

        cursor.execute.side_effect = execute
    conn = MagicMock()
    conn.cursor.return_value = cursor
    with (
        patch("src.cli.init_db.psycopg2.connect", return_value=conn),
        patch("src.cli.init_db.encrypt_password", return_value="SCRAM-SHA-256$4096:fake$verifier") as encrypt,
    ):
        create_app_user()
    return cursor, encrypt


def _statements(cursor):
    return [str(c.args[0]) for c in cursor.execute.call_args_list]


def test_the_app_role_is_not_granted_create_on_the_schema(master_env):
    cursor, _ = _run_create(role_exists=False)
    text = "\n".join(_statements(cursor))
    assert "GRANT USAGE ON SCHEMA public TO" in text
    assert "GRANT USAGE, CREATE" not in text
    assert "REVOKE CREATE ON SCHEMA public FROM" in text


def test_create_is_revoked_even_when_the_role_already_exists(master_env):
    cursor, _ = _run_create(role_exists=True)
    assert "REVOKE CREATE ON SCHEMA public FROM" in "\n".join(_statements(cursor))


def test_the_clear_text_password_is_never_in_a_statement(master_env):
    cursor, encrypt = _run_create(role_exists=False)
    everything = repr(cursor.execute.call_args_list)
    assert "apppw" not in everything
    encrypt.assert_called_once()
    assert encrypt.call_args.args[:2] == ("apppw", "nexusapp")
    statements = _statements(cursor)
    assert not any("CREATE USER" in s and "PASSWORD" in s for s in statements)
    alter = [s for s in statements if "ALTER ROLE" in s and "PASSWORD" in s]
    assert len(alter) == 1 and "SCRAM-SHA-256$4096:fake$verifier" in alter[0]


def test_statement_logging_is_switched_off_before_the_password_is_set(master_env):
    cursor, _ = _run_create(role_exists=False)
    statements = _statements(cursor)
    off = next(i for i, s in enumerate(statements) if "log_statement" in s)
    password = next(i for i, s in enumerate(statements) if "ALTER ROLE" in s and "PASSWORD" in s)
    assert off < password


def test_a_server_that_will_not_let_us_switch_logging_off_is_not_fatal(master_env):
    cursor, _ = _run_create(role_exists=False, set_error=errors.InsufficientPrivilege("permission denied"))
    assert any("ALTER ROLE" in s and "PASSWORD" in s for s in _statements(cursor))


def test_an_existing_role_keeps_its_password(master_env):
    cursor, encrypt = _run_create(role_exists=True)
    encrypt.assert_not_called()
    assert not any("PASSWORD" in s for s in _statements(cursor))


def test_tables_the_app_role_owns_are_handed_to_the_master_user(master_env):
    cursor, _ = _run_create(role_exists=True)
    text = "\n".join(_statements(cursor))
    assert "ALTER TABLE" in text and "OWNER TO" in text


def test_a_master_that_cannot_take_ownership_stops_with_an_explanation(master_env):
    cursor = MagicMock()
    cursor.fetchone.side_effect = [(1,), (False, False)]
    cursor.fetchall.return_value = [("users", "r")]

    def execute(query, *args):
        if "OWNER TO" in str(query):
            raise errors.InsufficientPrivilege("must be owner of table users")

    cursor.execute.side_effect = execute
    conn = MagicMock()
    conn.cursor.return_value = cursor
    with patch("src.cli.init_db.psycopg2.connect", return_value=conn):
        with pytest.raises(RuntimeError, match="DB_MASTER_USER cannot take ownership"):
            create_app_user()
    conn.close.assert_called_once()


def test_the_migration_url_carries_the_master_credentials(master_env):
    url = make_url(master_database_url())
    assert (url.username, url.password, url.host, url.database) == (
        "nexusadmin",
        "masterpw",
        "db.internal",
        "nexusdeploy",
    )
    assert url.query["sslmode"] == "require"


def test_there_is_no_migration_url_without_an_app_role(master_env, monkeypatch):
    monkeypatch.delenv("DB_APP_USER")
    assert master_database_url() is None


def test_create_schema_hands_the_migration_url_to_alembic(master_env):
    app = create_app("testing")
    seen = []

    def read_config():
        seen.append(current_app.config.get("MIGRATIONS_DATABASE_URI"))

    with patch("flask_migrate.upgrade", side_effect=read_config) as upgrade:
        create_schema(app, migrations_url="postgresql://nexusadmin:masterpw@db.internal/x")
    upgrade.assert_called_once()
    assert seen == ["postgresql://nexusadmin:masterpw@db.internal/x"]
    # The master password does not stay in the config once the upgrade is done.
    assert "MIGRATIONS_DATABASE_URI" not in app.config


def test_create_schema_drops_the_migration_url_when_the_upgrade_fails(master_env):
    app = create_app("testing")
    with patch("flask_migrate.upgrade", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            create_schema(app, migrations_url="postgresql://nexusadmin:masterpw@db.internal/x")
    assert "MIGRATIONS_DATABASE_URI" not in app.config


def test_create_schema_without_a_url_leaves_alembic_on_the_app_connection():
    app = create_app("testing")
    with patch("flask_migrate.upgrade"):
        create_schema(app)
    assert "MIGRATIONS_DATABASE_URI" not in app.config


@pytest.mark.parametrize(
    "has_privileges, keep_membership, grants",
    [(False, False, True), (True, False, False), (False, True, False)],
)
def test_the_master_is_granted_the_app_role_only_when_that_adds_something(
    master_env, has_privileges, keep_membership, grants
):
    cursor = MagicMock()
    cursor.fetchone.side_effect = [(1,), (has_privileges, keep_membership)]
    cursor.fetchall.return_value = [("users", "r")]
    conn = MagicMock()
    conn.cursor.return_value = cursor
    with patch("src.cli.init_db.psycopg2.connect", return_value=conn):
        create_app_user()
    statements = _statements(cursor)
    assert any("SQL('GRANT ')" in s and "SQL(' TO ')" in s and "ON " not in s for s in statements) is grants
    assert any("SQL('REVOKE ')" in s and "SQL(' FROM ')" in s and "ON " not in s for s in statements) is grants


# ── a real PostgreSQL ──────────────────────────────────────────────────────────────────────────────────


def _dsn(**changes):
    return make_url(TEST_URL).set(**changes).render_as_string(hide_password=False).replace("+psycopg2", "")


@pytest.fixture
def cluster():
    """A throwaway database and role name; both are removed afterwards."""
    suffix = uuid.uuid4().hex[:8]
    db_name, role = f"nexusdeploy_test_priv_{suffix}", f"nx_app_{suffix}"
    admin = psycopg2.connect(_dsn())
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute(f'CREATE DATABASE "{db_name}"')
    yield db_name, role, admin
    cur.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
    cur.execute(f'DROP ROLE IF EXISTS "{role}"')
    admin.close()


def _init_db(db_name, role, master_user=None, master_password=None):
    master = make_url(TEST_URL)
    app_url = make_url(TEST_URL).set(username=role, password="app-pw-1", database=db_name)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DB_", "SEED_")) and k != "TEST_DATABASE_URL"}
    env.update(
        DATABASE_URL=app_url.render_as_string(hide_password=False).replace("+psycopg2", ""),
        DB_MASTER_USER=master_user or master.username,
        DB_MASTER_PASSWORD=master_password or master.password,
        DB_APP_USER=role,
        DB_APP_PASSWORD="app-pw-1",
        DB_SSLMODE="disable",
        ENV="development",
        # the test database may be a container on another host name, which the seed treats as non-local
        ALLOW_DEFAULT_SEED="true",
        PYTHONIOENCODING="utf-8",
    )
    return subprocess.run(
        [sys.executable, "-m", "src.init_db"], cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=180
    )


def _as_app(db_name, role):
    conn = psycopg2.connect(_dsn(username=role, password="app-pw-1", database=db_name))
    conn.autocommit = True
    return conn


def _query(admin, db_name, sql_text, params=()):
    conn = psycopg2.connect(_dsn(database=db_name))
    try:
        cur = conn.cursor()
        cur.execute(sql_text, params)
        return cur.fetchall()
    finally:
        conn.close()


@needs_postgres
def test_init_db_leaves_the_app_role_without_create_or_ownership(cluster):
    db_name, role, admin = cluster
    result = _init_db(db_name, role)
    assert result.returncode == 0, result.stdout + result.stderr

    master = make_url(TEST_URL).username
    owners = {
        r[0]: r[1]
        for r in _query(admin, db_name, "SELECT tablename, tableowner FROM pg_tables WHERE schemaname = 'public'")
    }
    assert owners and set(owners.values()) == {master}
    assert "alembic_version" in owners and "users" in owners

    assert _query(admin, db_name, "SELECT has_schema_privilege(%s, 'public', 'CREATE')", (role,)) == [(False,)]
    assert _query(admin, db_name, "SELECT has_schema_privilege(%s, 'public', 'USAGE')", (role,)) == [(True,)]

    conn = _as_app(db_name, role)
    cur = conn.cursor()
    cur.execute("SELECT count(*) FROM users")
    cur.execute("SELECT count(*) FROM alembic_version")
    with pytest.raises(errors.InsufficientPrivilege):
        cur.execute("CREATE TABLE evil (id int)")
    with pytest.raises(errors.InsufficientPrivilege):
        cur.execute("DROP TABLE users")
    with pytest.raises(errors.InsufficientPrivilege):
        cur.execute("ALTER TABLE users ADD COLUMN evil int")
    conn.close()


@needs_postgres
def test_the_app_role_password_is_stored_hashed_and_still_works(cluster):
    db_name, role, admin = cluster
    assert _init_db(db_name, role).returncode == 0
    stored = _query(admin, db_name, "SELECT rolpassword FROM pg_authid WHERE rolname = %s", (role,))[0][0]
    assert stored.startswith("SCRAM-SHA-256$") and "app-pw-1" not in stored
    _as_app(db_name, role).close()


@needs_postgres
def test_a_second_run_changes_nothing_and_succeeds(cluster):
    db_name, role, admin = cluster
    assert _init_db(db_name, role).returncode == 0
    second = _init_db(db_name, role)
    assert second.returncode == 0, second.stdout + second.stderr


@needs_postgres
def test_tables_owned_by_the_app_role_from_an_earlier_deployment_are_handed_over(cluster):
    db_name, role, admin = cluster
    cur = admin.cursor()
    cur.execute(f"CREATE ROLE \"{role}\" LOGIN PASSWORD 'app-pw-1' NOSUPERUSER")
    conn = psycopg2.connect(_dsn(database=db_name))
    conn.autocommit = True
    c = conn.cursor()
    c.execute(f'GRANT USAGE, CREATE ON SCHEMA public TO "{role}"')
    conn.close()
    legacy = _as_app(db_name, role)
    legacy.cursor().execute("CREATE TABLE legacy_things (id serial PRIMARY KEY, name text)")
    legacy.close()

    result = _init_db(db_name, role)

    assert result.returncode == 0, result.stdout + result.stderr
    master = make_url(TEST_URL).username
    assert _query(admin, db_name, "SELECT tableowner FROM pg_tables WHERE tablename = 'legacy_things'") == [(master,)]
    conn = _as_app(db_name, role)
    conn.cursor().execute("SELECT count(*) FROM legacy_things")
    conn.cursor().execute("INSERT INTO legacy_things (name) VALUES ('still writable')")
    conn.close()


@needs_postgres
def test_a_non_superuser_master_takes_over_tables_from_an_app_role_it_created(cluster):
    """
    The managed-database case (RDS): the master is not a superuser, and it created the app role in the earlier
    deployment. From PostgreSQL 16 that leaves it a member with ADMIN only, which does not let it take the tables.
    """
    db_name, role, admin = cluster
    master = f"{role}_master"
    cur = admin.cursor()
    cur.execute(f"CREATE ROLE \"{master}\" LOGIN PASSWORD 'master-pw-1' NOSUPERUSER CREATEDB CREATEROLE")
    cur.execute(f'ALTER DATABASE "{db_name}" OWNER TO "{master}"')
    try:
        as_master = psycopg2.connect(_dsn(username=master, password="master-pw-1", database=db_name))
        as_master.autocommit = True
        c = as_master.cursor()
        c.execute(f"CREATE ROLE \"{role}\" LOGIN PASSWORD 'app-pw-1' NOSUPERUSER")
        c.execute(f'GRANT USAGE, CREATE ON SCHEMA public TO "{role}"')
        as_master.close()
        legacy = _as_app(db_name, role)
        legacy.cursor().execute("CREATE TABLE legacy_things (id serial PRIMARY KEY, name text)")
        legacy.close()

        result = _init_db(db_name, role, master, "master-pw-1")

        assert result.returncode == 0, result.stdout + result.stderr
        owner = _query(admin, db_name, "SELECT tableowner FROM pg_tables WHERE tablename = 'legacy_things'")
        assert owner == [(master,)]
        # The membership taken for the hand-over is given back.
        assert _query(admin, db_name, "SELECT pg_has_role(%s, %s, 'USAGE')", (master, role)) == [(False,)]
        conn = _as_app(db_name, role)
        conn.cursor().execute("INSERT INTO legacy_things (name) VALUES ('still writable')")
        conn.close()
    finally:
        cur.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        cur.execute(f'DROP ROLE IF EXISTS "{role}"')
        cur.execute(f'DROP ROLE IF EXISTS "{master}"')
