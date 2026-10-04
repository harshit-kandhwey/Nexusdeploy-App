"""init_db creates the smoke-test probe account from SMOKE_USER and SMOKE_PASSWORD. It is a developer
with no admin rights, idempotent, and the smoke test logs in with it."""

import pytest

from src.cli.init_db import ensure_probe_account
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
