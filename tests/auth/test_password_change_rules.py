"""Who may set a password, and what proves it. Changing your own needs your current password: a stolen
access token alone must not be enough to take an account. An admin may set a non-admin's password
(audited, their sessions end); another admin's password changes only through the reset email."""

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.user import User


def _login(client, username, password):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


@pytest.fixture
def me_id(client, auth_headers):
    return client.get("/api/v1/auth/me", headers=auth_headers).json["id"]


def test_changing_your_own_password_needs_the_current_one(client, auth_headers, me_id):
    r = client.put(f"/api/v1/users/{me_id}", headers=auth_headers, json={"password": "a-brand-new-pass-1"})
    assert r.status_code == 400
    assert "current_password" in r.get_json()["error"]
    assert _login(client, "testuser", "password123").status_code == 200  # unchanged


def test_a_wrong_current_password_changes_nothing(client, auth_headers, me_id):
    body = {"current_password": "not-my-password", "password": "a-brand-new-pass-1", "full_name": "Renamed"}
    r = client.put(f"/api/v1/users/{me_id}", headers=auth_headers, json=body)
    assert r.status_code == 400
    assert _login(client, "testuser", "password123").status_code == 200
    assert client.get("/api/v1/auth/me", headers=auth_headers).get_json()["full_name"] != "Renamed"


def test_the_right_current_password_changes_it(client, auth_headers, me_id):
    body = {"current_password": "password123", "password": "a-brand-new-pass-1"}
    assert client.put(f"/api/v1/users/{me_id}", headers=auth_headers, json=body).status_code == 200
    assert _login(client, "testuser", "a-brand-new-pass-1").status_code == 200


def test_an_update_that_does_not_touch_the_password_needs_no_current_password(client, auth_headers, me_id):
    r = client.put(f"/api/v1/users/{me_id}", headers=auth_headers, json={"full_name": "New Name"})
    assert r.status_code == 200


def test_an_admin_changing_their_own_password_also_needs_the_current_one(client, admin_headers):
    admin_id = client.get("/api/v1/auth/me", headers=admin_headers).get_json()["id"]
    r = client.put(f"/api/v1/users/{admin_id}", headers=admin_headers, json={"password": "another-admin-pass-1"})
    assert r.status_code == 400


def test_an_admin_setting_a_users_password_is_audited(app, client, admin_headers, me_id):
    r = client.put(f"/api/v1/users/{me_id}", headers=admin_headers, json={"password": "reset-by-admin-1"})
    assert r.status_code == 200
    with app.app_context():
        row = AuditLog.query.filter_by(action="password_set", entity_type="user", entity_id=me_id).one()
        assert row.changes == {} and "password" not in str(row.changes)


def test_an_admin_cannot_set_another_admins_password(app, client, admin_headers):
    with app.app_context():
        other = User(email="admin2@test.com", username="admin2", full_name="Admin 2", role="admin")
        other.set_password("admin2-original-pw")
        db.session.add(other)
        db.session.commit()
        other_id = other.id

    r = client.put(f"/api/v1/users/{other_id}", headers=admin_headers, json={"password": "taken-over-pass-1"})

    assert r.status_code == 403
    assert "reset email" in r.get_json()["error"]
    assert _login(client, "admin2", "admin2-original-pw").status_code == 200
