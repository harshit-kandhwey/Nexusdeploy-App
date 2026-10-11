"""init_db creates the smoke-test probe account from SMOKE_USER and SMOKE_PASSWORD. It is a developer
with no admin rights, idempotent, and the smoke test logs in with it."""

import pytest

from src.cli.init_db import _is_local_database, ensure_probe_account
from src.extensions import db
from src.models.user import User


@pytest.fixture
def probe_env(monkeypatch):
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password-123")
    return monkeypatch


def test_the_probe_account_is_created_as_a_developer(app, probe_env):
    with app.app_context():
        ensure_probe_account(app)
        probe = User.query.filter_by(username="smoke-probe").one()
        assert probe.role == "developer"
        assert probe.is_active is True
        assert probe.check_password("probe-password-123")


def test_running_it_again_updates_the_password_and_adds_no_second_account(app, probe_env):
    with app.app_context():
        ensure_probe_account(app)
        probe_env.setenv("SMOKE_PASSWORD", "rotated-probe-pw-456")
        ensure_probe_account(app)
        accounts = User.query.filter_by(username="smoke-probe").all()
        assert len(accounts) == 1
        assert accounts[0].check_password("rotated-probe-pw-456")


def test_nothing_happens_when_the_probe_variables_are_unset(app, monkeypatch):
    monkeypatch.delenv("SMOKE_USER", raising=False)
    monkeypatch.delenv("SMOKE_PASSWORD", raising=False)
    with app.app_context():
        ensure_probe_account(app)
        assert User.query.filter_by(username="smoke-probe").first() is None


def test_a_user_without_a_password_is_refused(app, monkeypatch):
    monkeypatch.setenv("SMOKE_USER", "smoke-probe")
    monkeypatch.delenv("SMOKE_PASSWORD", raising=False)
    with app.app_context():
        with pytest.raises(RuntimeError, match="SMOKE_PASSWORD"):
            ensure_probe_account(app)


# ── only the probe account is ever touched ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "role, email", [("admin", "admin@x.com"), ("developer", "someone@x.com"), ("manager", "m@x.com")]
)
def test_an_existing_account_that_is_not_the_probe_is_refused_and_left_alone(app, probe_env, role, email):
    """SMOKE_USER=admin used to reset the real admin's password and reactivate it."""
    probe_env.setenv("SMOKE_USER", "taken")
    with app.app_context():
        existing = User(email=email, username="taken", full_name="Real", role=role, is_active=False)
        existing.set_password("original-password-1")
        db.session.add(existing)
        db.session.commit()

        with pytest.raises(RuntimeError, match="not the probe account"):
            ensure_probe_account(app)

        again = User.query.filter_by(username="taken").one()
        assert again.is_active is False and again.role == role
        assert again.check_password("original-password-1")


def test_a_previously_created_probe_is_still_updated(app, probe_env):
    with app.app_context():
        ensure_probe_account(app)
        probe = User.query.filter_by(username="smoke-probe").one()
        probe.is_active = False
        db.session.commit()
        ensure_probe_account(app)
        assert User.query.filter_by(username="smoke-probe").one().is_active is True


def test_the_username_is_lowercased_like_every_other(app, probe_env):
    probe_env.setenv("SMOKE_USER", "Smoke-Probe")
    with app.app_context():
        ensure_probe_account(app)
        assert User.query.filter_by(username="smoke-probe").one().email == "smoke-probe@probe.invalid"


def test_a_password_without_a_user_is_refused(app, monkeypatch):
    """The smoke test no longer guesses a user name, so init_db must not either."""
    monkeypatch.delenv("SMOKE_USER", raising=False)
    monkeypatch.setenv("SMOKE_PASSWORD", "probe-password-123")
    with app.app_context():
        with pytest.raises(RuntimeError, match="SMOKE_USER"):
            ensure_probe_account(app)


def test_the_account_is_created_under_the_initialiser_lock(app, probe_env):
    from contextlib import contextmanager
    from unittest.mock import patch

    entered = []

    @contextmanager
    def lock(database):
        entered.append(database)
        yield

    with app.app_context(), patch("src.cli.init_db._init_lock", lock):
        ensure_probe_account(app)
    assert len(entered) == 1


def test_a_probe_created_by_a_concurrent_initialiser_is_adopted_not_a_crash(app, probe_env):
    from unittest.mock import patch

    from sqlalchemy.exc import IntegrityError

    with app.app_context():
        real_commit = db.session.commit
        calls = {"n": 0}

        def commit_losing_the_race():
            calls["n"] += 1
            if calls["n"] == 1:
                other = User(
                    email="smoke-probe@probe.invalid", username="smoke-probe", full_name="Smoke probe", role="developer"
                )
                other.set_password("whatever")
                db.session.rollback()
                db.session.add(other)
                real_commit()
                raise IntegrityError("INSERT", {}, Exception("duplicate"))
            return real_commit()

        with patch.object(db.session, "commit", commit_losing_the_race):
            ensure_probe_account(app)

        assert User.query.filter_by(username="smoke-probe").one().check_password("probe-password-123")


# ── what counts as a local database ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "uri",
    [
        "sqlite:///dev.db",
        "sqlite:///:memory:",
        "postgresql://u:p@localhost/db",
        "postgresql://u:p@127.0.0.1:5432/db",
        "postgresql://u:p@[::1]/db",
        "postgresql:///db",
        "postgresql:///db?host=/var/run/postgresql",
        "postgresql://u:p@/db?host=localhost",
    ],
)
def test_local_databases(uri):
    assert _is_local_database(uri) is True


@pytest.mark.parametrize(
    "uri",
    [
        "postgresql://u:p@db.internal/db",
        "postgresql://u:p@10.0.0.5/db",
        "postgresql:///db?host=db.example.com",
        "postgresql://u:p@/db?host=10.1.2.3",
    ],
)
def test_remote_databases_including_a_host_in_the_query_string(uri):
    assert _is_local_database(uri) is False
