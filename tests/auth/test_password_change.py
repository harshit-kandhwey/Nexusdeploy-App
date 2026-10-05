"""
D14: changing a password ends every session opened with the old one.
"""

import pytest


def _tokens(client, username="testuser", password="password123"):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.json
    return (
        {"Authorization": f"Bearer {r.json['access_token']}"},
        {"Authorization": f"Bearer {r.json['refresh_token']}"},
    )


@pytest.fixture
def me_id(client, auth_headers):
    return client.get("/api/v1/auth/me", headers=auth_headers).json["id"]


def test_changing_your_own_password_revokes_your_existing_tokens(client, me_id):
    access, refresh = _tokens(client)
    other_access, other_refresh = _tokens(client)  # a second session

    r = client.put(
        f"/api/v1/users/{me_id}",
        headers=access,
        json={"current_password": "password123", "password": "a-brand-new-pass-1"},
    )

    assert r.status_code == 200
    for headers in (access, other_access):
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    for headers in (refresh, other_refresh):
        assert client.post("/api/v1/auth/refresh", headers=headers).status_code == 401


def test_the_new_password_works_and_the_old_one_does_not(client, me_id):
    access, _ = _tokens(client)
    client.put(
        f"/api/v1/users/{me_id}",
        headers=access,
        json={"current_password": "password123", "password": "a-brand-new-pass-1"},
    )

    old = client.post("/api/v1/auth/login", json={"username": "testuser", "password": "password123"})
    new_access, _ = _tokens(client, password="a-brand-new-pass-1")

    assert old.status_code == 401
    assert client.get("/api/v1/auth/me", headers=new_access).status_code == 200


def test_an_admin_resetting_a_password_revokes_that_users_tokens_only(client, me_id, admin_headers):
    user_access, user_refresh = _tokens(client)

    r = client.put(f"/api/v1/users/{me_id}", headers=admin_headers, json={"password": "reset-by-admin-1"})

    assert r.status_code == 200
    assert client.get("/api/v1/auth/me", headers=user_access).status_code == 401
    assert client.post("/api/v1/auth/refresh", headers=user_refresh).status_code == 401
    assert client.get("/api/v1/auth/me", headers=admin_headers).status_code == 200


def test_an_update_without_a_password_keeps_sessions(client, me_id):
    access, refresh = _tokens(client)

    r = client.put(f"/api/v1/users/{me_id}", headers=access, json={"full_name": "New Name"})

    assert r.status_code == 200
    assert client.get("/api/v1/auth/me", headers=access).status_code == 200
    assert client.post("/api/v1/auth/refresh", headers=refresh).status_code == 200


def test_a_rejected_password_keeps_sessions(client, me_id):
    access, _ = _tokens(client)

    r = client.put(
        f"/api/v1/users/{me_id}", headers=access, json={"current_password": "password123", "password": "short"}
    )

    assert r.status_code == 400
    assert client.get("/api/v1/auth/me", headers=access).status_code == 200
