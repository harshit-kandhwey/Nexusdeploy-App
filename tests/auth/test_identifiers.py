"""
D7: registration hygiene. Emails and usernames are validated, stored lowercase, compared
case-insensitively, and unique regardless of case (enforced by the database as well).
"""

from contextlib import contextmanager

import pytest
from alembic.script import ScriptDirectory
from conftest import complete_registration, reset_schema
from flask import current_app
from flask_migrate import upgrade
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src import create_app
from src.extensions import db
from src.models.user import User
from src.utils.validation import ValidationError, validate_email, validate_username


@contextmanager
def legacy_rows():
    """
    Let a mixed-case row in, as a database from before the lowercase CHECK constraints would hold. The
    constraints now refuse such a row, so the application's case-insensitive lookups (kept for the
    rollout of the migration) are exercised by switching them off for the insert.
    """
    constraints = ("ck_users_username_lowercase", "ck_users_email_lowercase")
    if db.engine.dialect.name == "sqlite":
        db.session.execute(text("PRAGMA ignore_check_constraints = ON"))
    else:
        for name in constraints:
            db.session.execute(text(f"ALTER TABLE users DROP CONSTRAINT IF EXISTS {name}"))
    try:
        yield
    finally:
        db.session.commit()
        if db.engine.dialect.name == "sqlite":
            db.session.execute(text("PRAGMA ignore_check_constraints = OFF"))


# ── validators ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["alice", "Alice_01", "a.b-c", "abc", "A" * 50, "9lives"])
def test_valid_usernames_are_lowercased(value):
    assert validate_username(value) == value.lower()


@pytest.mark.parametrize(
    "value,fragment",
    [
        (123, "must be a string"),
        (None, "must be a string"),
        (["a"], "must be a string"),
        ("", "must not be empty"),
        ("  ", "must not be empty"),
        ("ab", "at least 3"),
        ("a" * 51, "at most 50"),
        ("has space", "may only contain"),
        ("semi;colon", "may only contain"),
        ("<script>", "may only contain"),
        ("-leading", "may only contain"),
        (".leading", "may only contain"),
        ("café", "may only contain"),
        ("pаypal", "may only contain"),  # Cyrillic a
        ("adm​in", "may only contain"),  # zero-width space
        ("ali\nce", "may only contain"),
    ],
)
def test_invalid_usernames(value, fragment):
    with pytest.raises(ValidationError, match=fragment):
        validate_username(value)


def test_username_is_trimmed_before_checking():
    assert validate_username("  Alice  ") == "alice"


def test_email_is_trimmed_before_checking():
    assert validate_email("  A@X.com\n") == "a@x.com"


@pytest.mark.parametrize("value", ["a@x.com", "First.Last+tag@Sub.Example.ORG", "a_b-c%d@x-y.co", "A@X.IO"])
def test_valid_emails_are_lowercased(value):
    assert validate_email(value) == value.lower()


@pytest.mark.parametrize(
    "value",
    [
        123,
        None,
        [],
        "",
        "plain",
        "no-at.example.com",
        "@x.com",
        "a@",
        "a@x",
        "a@x.",
        "a@@x.com",
        "a b@x.com",
        "a@x..com",
        "a..b@x.com",
        "a@x.c",
        "é@x.com",
        "a@" + "b" * 120 + ".com",
    ],
)
def test_invalid_emails(value):
    with pytest.raises(ValidationError):
        validate_email(value)


def test_email_at_the_column_limit_is_accepted():
    email = "a" * (120 - len("@x.com")) + "@x.com"
    assert len(email) == 120 and validate_email(email) == email


# ── registration and login ───────────────────────────────────────────────────


def _register(client, **overrides):
    """Step one of a registration: the request that asks for the emailed link."""
    body = {"email": "Alice@Example.com", "username": "Alice", "full_name": "Alice"}
    body.update(overrides)
    return client.post("/api/v1/auth/register", json=body)


def _complete(client, **overrides):
    """Both steps; the response is that of the confirmation (201 on success)."""
    fields = {"email": "Alice@Example.com", "username": "Alice", "password": "password123", "full_name": "Alice"}
    fields.update(overrides)
    return complete_registration(client, **fields)


def test_registration_stores_and_returns_lowercase(app, client):
    r = _complete(client)

    assert r.status_code == 201
    assert r.json["user"]["username"] == "alice"
    with app.app_context():
        user = User.query.one()
        assert (user.username, user.email) == ("alice", "alice@example.com")


def test_a_differently_cased_duplicate_username_is_a_409(client):
    assert _complete(client).status_code == 201

    r = _complete(client, email="other@example.com", username="ALICE")

    assert r.status_code == 409 and r.json["error"] == "Email or username is not available"


def test_a_differently_cased_duplicate_email_is_a_409(client):
    assert _complete(client).status_code == 201

    r = _complete(client, email="ALICE@EXAMPLE.COM", username="alice2")

    assert r.status_code == 409 and r.json["error"] == "Email or username is not available"


@pytest.mark.parametrize(
    "field,bad", [("email", "not-an-email"), ("username", "a b"), ("email", 5), ("username", ["x"])]
)
def test_bad_identifiers_are_a_400_and_register_nothing(app, client, field, bad):
    r = _register(client, **{field: bad})

    assert r.status_code == 400 and field in r.json["error"]
    with app.app_context():
        assert User.query.count() == 0


@pytest.mark.parametrize("attempt", ["alice", "Alice", "ALICE", "  alice  "])
def test_login_ignores_case_and_surrounding_space(client, attempt):
    _complete(client)

    r = client.post("/api/v1/auth/login", json={"username": attempt, "password": "password123"})

    assert r.status_code == 200


def test_login_finds_a_legacy_mixed_case_row(app, client):
    """Rows written before identifiers were lowercased may still be mixed case."""
    with app.app_context(), legacy_rows():
        user = User(email="Legacy@X.com", username="LegacyUser", full_name="L")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    for attempt in ("LegacyUser", "legacyuser", "LEGACYUSER"):
        assert (
            client.post("/api/v1/auth/login", json={"username": attempt, "password": "password123"}).status_code == 200
        )


def test_registering_against_a_legacy_mixed_case_row_is_a_409(app, client):
    with app.app_context(), legacy_rows():
        user = User(email="Legacy@X.com", username="LegacyUser", full_name="L")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    # Both answer with the one generic message; the status is the 409 of the application check.
    by_email = _complete(client, email="legacy@x.com", username="other")
    by_username = _complete(client, email="new@x.com", username="legacyuser")

    assert (by_email.status_code, by_email.json["error"]) == (409, "Email or username is not available")
    assert (by_username.status_code, by_username.json["error"]) == (409, "Email or username is not available")


# ── the database enforces it too ─────────────────────────────────────────────


def _insert(username, email):
    db.session.execute(
        text(
            "INSERT INTO users (username, email, password_hash, role, is_active, token_version)"
            " VALUES (:u, :e, 'x', 'developer', :a, 0)"
        ),
        {"u": username, "e": email, "a": True},
    )
    db.session.commit()


def test_the_database_refuses_a_username_that_differs_only_by_case(app):
    with app.app_context():
        _insert("bob", "bob@x.com")
        with pytest.raises(IntegrityError):
            _insert("BOB", "other@x.com")
        db.session.rollback()


def test_the_database_refuses_an_email_that_differs_only_by_case(app):
    with app.app_context():
        _insert("bob", "bob@x.com")
        with pytest.raises(IntegrityError):
            _insert("bobby", "BOB@X.COM")
        db.session.rollback()


# ── the migration ────────────────────────────────────────────────────────────

PREVIOUS = "c5d2e9a41f68"


@pytest.fixture
def migrating_app():
    """An empty schema built by the migrations, stopped before the lowercase migration."""
    app = create_app("testing")
    with app.app_context():
        reset_schema()
        upgrade(revision=PREVIOUS)
        yield app
        reset_schema()
        db.engine.dispose()


def _raw_user(username, email):
    db.session.execute(
        text(
            "INSERT INTO users (username, email, password_hash, role, is_active, token_version)"
            " VALUES (:u, :e, 'x', 'developer', :a, 0)"
        ),
        {"u": username, "e": email, "a": True},
    )


def test_the_migration_lowercases_existing_rows(migrating_app):
    _raw_user("MixedCase", "Mixed@Case.COM")
    _raw_user("already", "already@x.com")
    db.session.commit()

    upgrade()

    rows = db.session.execute(text("SELECT username, email FROM users ORDER BY id")).all()
    assert [tuple(r) for r in rows] == [("mixedcase", "mixed@case.com"), ("already", "already@x.com")]


def _messages(error):
    """The text of an exception and everything it was raised from (alembic wraps failures)."""
    parts = []
    while error is not None:
        parts.append(str(error))
        error = error.__cause__ or error.__context__
    return " | ".join(parts)


def test_the_migration_stops_on_case_collisions_and_names_ids_not_emails(migrating_app):
    _raw_user("Dup", "one@x.com")
    _raw_user("dup", "two@x.com")
    _raw_user("ok", "Same@x.com")
    _raw_user("ok2", "same@x.com")
    db.session.commit()

    with pytest.raises((Exception, SystemExit)) as exc:
        upgrade()

    message = _messages(exc.value)
    assert "have the same username apart from letter case" in message
    assert "have the same email apart from letter case" in message
    assert "one@x.com" not in message and "same@x.com" not in message.lower()
    # nothing was changed
    db.session.rollback()
    assert db.session.execute(text("SELECT username FROM users WHERE id = 1")).scalar() == "Dup"


def test_after_the_migration_the_database_refuses_case_duplicates(migrating_app):
    _raw_user("bob", "bob@x.com")
    db.session.commit()

    upgrade()

    with pytest.raises(IntegrityError):
        _raw_user("BOB", "other@x.com")
        db.session.commit()
    db.session.rollback()
    with pytest.raises(IntegrityError):
        _raw_user("other", "BOB@X.COM")
        db.session.commit()
    db.session.rollback()


def test_the_migration_history_still_has_one_head(migrating_app):
    scripts = ScriptDirectory(current_app.extensions["migrate"].directory)

    assert len(scripts.get_heads()) == 1
