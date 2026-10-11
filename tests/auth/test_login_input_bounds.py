"""The login fields are bounded and free of control characters before they reach a query, a key or a log."""

import pytest

from src import extensions
from src.models.audit_log import AuditLog

NUL = "\u0000"


@pytest.fixture
def lockout_on(monkeypatch):
    """Lockout is off in the testing config; request this before `client` so the app is built with it on."""
    monkeypatch.setenv("LOGIN_LOCKOUT_THRESHOLD", "5")
    yield
    for key in list(extensions.redis_client.scan_iter("login_*")):
        extensions.redis_client.delete(key)


def login(client, username, password="whatever-it-is"):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def test_a_nul_in_the_name_is_a_400(client, auth_headers):
    # On PostgreSQL this used to reach the driver, which refuses the literal: a 500 outside the lockout counters.
    response = login(client, "a" + NUL + "b")
    assert response.status_code == 400
    assert "control characters" in response.get_json()["error"]


def test_any_control_character_in_the_name_is_a_400(client, auth_headers):
    for name in ("a\r\nb", "a\tb", "a\x1bb"):
        assert login(client, name).status_code == 400


def test_a_name_longer_than_the_column_is_a_400(client, auth_headers):
    assert login(client, "a" * 81).status_code == 400
    assert login(client, "a" * 80).status_code == 401


def test_a_huge_name_creates_no_redis_key(lockout_on, client, auth_headers):
    # With lockout on, every failed login writes keys named after the typed name.
    login(client, "x" * 500_000)
    keys = [k for k in extensions.redis_client.scan_iter("login_*") if len(k) > 200]
    assert keys == []


def test_a_password_over_a_thousand_characters_is_a_400(client, auth_headers):
    assert login(client, "testuser", "p" * 1025).status_code == 400
    assert login(client, "testuser", "p" * 1024).status_code == 401


def test_a_password_that_fails_the_registration_policy_is_still_a_401(client, auth_headers):
    assert login(client, "testuser", "x").status_code == 401
    assert login(client, "testuser", "a" * 200).status_code == 401


def test_the_audit_row_keeps_a_name_that_has_the_shape_of_one(client, auth_headers):
    login(client, "nobody.here")
    with client.application.app_context():
        row = AuditLog.query.filter_by(action="login_failed").order_by(AuditLog.id.desc()).first()
        assert row.changes == {"username": "nobody.here"}


def test_the_audit_row_does_not_keep_what_is_not_a_name(client, auth_headers):
    login(client, "my password is hunter2!")
    with client.application.app_context():
        row = AuditLog.query.filter_by(action="login_failed").order_by(AuditLog.id.desc()).first()
        assert "hunter2" not in str(row.changes)
