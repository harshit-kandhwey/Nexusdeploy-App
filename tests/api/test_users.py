"""
Tests for /api/v1/users endpoints.
Coverage target: users.py lines 26-27, 42-50, 57-112, 120-123
"""

import pytest

from src.extensions import db
from src.models.user import User

# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def admin_user_id(client, admin_headers):
    """Return the ID of the admin user who owns admin_headers."""
    r = client.get("/api/v1/auth/me", headers=admin_headers)
    assert r.status_code == 200
    return r.json["id"]


@pytest.fixture
def dev_user_id(client, auth_headers):
    """Return the ID of the developer user who owns auth_headers."""
    r = client.get("/api/v1/auth/me", headers=auth_headers)
    assert r.status_code == 200
    return r.json["id"]


# ── GET /users ─────────────────────────────────────────────────────────────────


def test_get_users_as_admin(client, admin_headers):
    r = client.get("/api/v1/users", headers=admin_headers)
    assert r.status_code == 200
    assert "users" in r.json
    assert "total" in r.json
    assert r.json["total"] >= 1


def test_get_users_as_developer_forbidden(client, auth_headers):
    r = client.get("/api/v1/users", headers=auth_headers)
    assert r.status_code == 403


def test_get_users_unauthenticated(client):
    r = client.get("/api/v1/users")
    assert r.status_code == 401


# ── GET /users/<id> ────────────────────────────────────────────────────────────


def test_get_user_self(client, auth_headers, dev_user_id):
    """A developer can fetch their own profile."""
    r = client.get(f"/api/v1/users/{dev_user_id}", headers=auth_headers)
    assert r.status_code == 200
    assert r.json["id"] == dev_user_id
    # email included when fetching own profile
    assert "email" in r.json


def test_get_user_as_admin_includes_email(client, admin_headers, dev_user_id):
    """Admin fetching another user's profile gets email."""
    r = client.get(f"/api/v1/users/{dev_user_id}", headers=admin_headers)
    assert r.status_code == 200
    assert "email" in r.json


def test_get_user_nonexistent(client, auth_headers):
    r = client.get("/api/v1/users/99999", headers=auth_headers)
    assert r.status_code == 404


def test_get_user_unauthenticated(client, dev_user_id):
    r = client.get(f"/api/v1/users/{dev_user_id}")
    assert r.status_code == 401


# ── PUT /users/<id> ────────────────────────────────────────────────────────────


def test_update_own_full_name(client, auth_headers, dev_user_id):
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=auth_headers, json={"full_name": "Updated Name"})
    assert r.status_code == 200
    assert r.json["full_name"] == "Updated Name"


def test_update_own_password(client, auth_headers, dev_user_id):
    r = client.put(
        f"/api/v1/users/{dev_user_id}",
        headers=auth_headers,
        json={"current_password": "password123", "password": "NewPassword123!"},
    )
    assert r.status_code == 200


def test_update_other_user_as_developer_forbidden(client, auth_headers, admin_user_id):
    """Developer cannot update another user's profile."""
    r = client.put(f"/api/v1/users/{admin_user_id}", headers=auth_headers, json={"full_name": "Hacked"})
    assert r.status_code == 403


def test_update_user_no_data(client, auth_headers, dev_user_id):
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=auth_headers, json=None, content_type="application/json")
    assert r.status_code == 400


def test_admin_can_update_role(client, admin_headers, dev_user_id):
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"role": "manager"})
    assert r.status_code == 200
    assert r.json["role"] == "manager"


def test_admin_update_invalid_role(client, admin_headers, dev_user_id):
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"role": "superuser"})
    assert r.status_code == 400


def test_admin_can_deactivate_user(client, admin_headers, dev_user_id):
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"is_active": False})
    assert r.status_code == 200
    assert r.json["is_active"] is False


def test_admin_update_is_active_invalid_type(client, admin_headers, dev_user_id):
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"is_active": "yes"})
    assert r.status_code == 400


def test_admin_can_assign_team(client, admin_headers, dev_user_id):
    """Admin can set team_id to None (remove from team)."""
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"team_id": None})
    assert r.status_code == 200
    assert r.json.get("team_id") is None


def test_admin_assign_nonexistent_team(client, admin_headers, dev_user_id):
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"team_id": 99999})
    assert r.status_code == 400


# ── DELETE /users/<id> ─────────────────────────────────────────────────────────


def test_delete_user_as_admin(client, admin_headers, dev_user_id):
    """Soft-delete: sets is_active=False, user still exists."""
    r = client.delete(f"/api/v1/users/{dev_user_id}", headers=admin_headers)
    assert r.status_code == 200

    # Verify user is deactivated, not removed
    with client.application.app_context():
        user = db.session.get(User, dev_user_id)
        assert user is not None
        assert user.is_active is False


def test_delete_user_as_developer_forbidden(client, auth_headers, dev_user_id):
    r = client.delete(f"/api/v1/users/{dev_user_id}", headers=auth_headers)
    assert r.status_code == 403


def test_delete_nonexistent_user(client, admin_headers):
    r = client.delete("/api/v1/users/99999", headers=admin_headers)
    assert r.status_code == 404


# ── D1: deactivated users lose access ─────────────────────────────────────────


def _login_tokens(client, username="testuser", password="password123"):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return (
        {"Authorization": f'Bearer {r.json["access_token"]}'},
        {"Authorization": f'Bearer {r.json["refresh_token"]}'},
    )


def test_deleted_user_access_token_rejected_everywhere(client, admin_headers, dev_user_id):
    access, _ = _login_tokens(client)
    assert client.delete(f"/api/v1/users/{dev_user_id}", headers=admin_headers).status_code == 200

    assert client.get(f"/api/v1/users/{dev_user_id}", headers=access).status_code == 401
    assert client.put(f"/api/v1/users/{dev_user_id}", headers=access, json={"full_name": "x"}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=access).status_code == 401


def test_deleted_user_refresh_token_rejected(client, admin_headers, dev_user_id):
    _, refresh = _login_tokens(client)
    assert client.delete(f"/api/v1/users/{dev_user_id}", headers=admin_headers).status_code == 200

    assert client.post("/api/v1/auth/refresh", headers=refresh).status_code == 401


def test_put_is_active_false_revokes_existing_tokens(client, admin_headers, dev_user_id):
    access, refresh = _login_tokens(client)
    r = client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"is_active": False})
    assert r.status_code == 200

    assert client.get(f"/api/v1/users/{dev_user_id}", headers=access).status_code == 401
    assert client.post("/api/v1/auth/refresh", headers=refresh).status_code == 401


def test_reactivation_does_not_resurrect_old_tokens(client, admin_headers, dev_user_id):
    access, _ = _login_tokens(client)
    client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"is_active": False})
    client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"is_active": True})

    assert client.get(f"/api/v1/users/{dev_user_id}", headers=access).status_code == 401

    fresh, _ = _login_tokens(client)
    assert client.get(f"/api/v1/users/{dev_user_id}", headers=fresh).status_code == 200


def test_setting_is_active_true_on_active_user_keeps_tokens(client, admin_headers, dev_user_id):
    access, _ = _login_tokens(client)
    client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"is_active": True})

    assert client.get(f"/api/v1/users/{dev_user_id}", headers=access).status_code == 200


@pytest.mark.parametrize("method", ["get", "put"])
def test_inactive_flag_set_directly_is_403_on_user_routes(client, auth_headers, dev_user_id, method):
    """Defence in depth: even without a version bump (e.g. an out-of-band DB
    change), the user routes themselves reject a disabled account."""
    with client.application.app_context():
        db.session.get(User, dev_user_id).is_active = False
        db.session.commit()

    kwargs = {"json": {"full_name": "x"}} if method == "put" else {}
    r = getattr(client, method)(f"/api/v1/users/{dev_user_id}", headers=auth_headers, **kwargs)
    assert r.status_code == 403


def test_token_without_version_claim_is_accepted_for_version_zero_user(client, app, dev_user_id):
    """Tokens minted before the tv claim existed must survive a rolling deploy."""
    from flask_jwt_extended import create_access_token

    with app.app_context():
        token = create_access_token(identity=str(dev_user_id))

    r = client.get(f"/api/v1/users/{dev_user_id}", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


# ── GDPR export/erasure ───────────────────────────────────────────────────────


@pytest.fixture
def dev_user_content(app, dev_user_id):
    """A project, a task created by and assigned to dev_user, and a comment they wrote --
    enough real content across every resource the export endpoint reports."""
    from src.models.comment import Comment
    from src.models.project import Project
    from src.models.task import Task

    with app.app_context():
        team_id = db.session.get(User, dev_user_id).team_id
        project = Project(name="Export Test Project", team_id=team_id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="Export Test Task", project_id=project.id, creator_id=dev_user_id, assignee_id=dev_user_id)
        db.session.add(task)
        db.session.commit()
        comment = Comment(content="a comment", task_id=task.id, author_id=dev_user_id)
        db.session.add(comment)
        db.session.commit()
        return {"task_id": task.id, "project_id": project.id}


def test_export_own_data(client, auth_headers, dev_user_id, dev_user_content):
    r = client.get(f"/api/v1/users/{dev_user_id}/export", headers=auth_headers)
    assert r.status_code == 200
    assert r.json["profile"]["id"] == dev_user_id
    assert len(r.json["created_tasks"]) == 1
    assert len(r.json["assigned_tasks"]) == 1
    assert len(r.json["comments"]) == 1
    assert r.json["created_tasks"][0]["id"] == dev_user_content["task_id"]


def test_export_lists_the_tasks_the_user_watches(app, client, auth_headers, dev_user_id, dev_user_content):
    from src.models.task import Task

    with app.app_context():
        user = db.session.get(User, dev_user_id)
        task = db.session.get(Task, dev_user_content["task_id"])
        user.watched_tasks.append(task)
        db.session.commit()

    r = client.get(f"/api/v1/users/{dev_user_id}/export", headers=auth_headers)

    assert [t["id"] for t in r.json["watched_tasks"]] == [dev_user_content["task_id"]]


def test_export_someone_elses_data_as_developer_is_forbidden(client, auth_headers, admin_user_id):
    r = client.get(f"/api/v1/users/{admin_user_id}/export", headers=auth_headers)
    assert r.status_code == 404


def test_export_someone_elses_data_as_admin(client, admin_headers, dev_user_id, dev_user_content):
    r = client.get(f"/api/v1/users/{dev_user_id}/export", headers=admin_headers)
    assert r.status_code == 200
    assert r.json["profile"]["id"] == dev_user_id


def test_erase_own_account(client, auth_headers, dev_user_id):
    r = client.post(f"/api/v1/users/{dev_user_id}/erase", headers=auth_headers)
    assert r.status_code == 200

    with client.application.app_context():
        user = db.session.get(User, dev_user_id)
        assert user.email == f"erased-user-{dev_user_id}@erased.invalid"
        assert user.username == f"erased-user-{dev_user_id}"
        assert user.full_name is None
        assert user.is_active is False


def test_erasing_revokes_existing_tokens(client, auth_headers, dev_user_id):
    client.post(f"/api/v1/users/{dev_user_id}/erase", headers=auth_headers)
    r = client.get(f"/api/v1/users/{dev_user_id}", headers=auth_headers)
    assert r.status_code == 401  # the token itself is revoked, same as delete_user (D1)


def test_erasing_makes_the_old_password_unusable(client, auth_headers, dev_user_id):
    client.post(f"/api/v1/users/{dev_user_id}/erase", headers=auth_headers)

    with client.application.app_context():
        assert db.session.get(User, dev_user_id).check_password("password123") is False


def test_erasing_an_already_deactivated_user_still_ends_their_tokens(client, admin_headers, dev_user_id):
    """Deactivation bumps token_version only on the active-to-inactive step; erase must not rely on it."""
    client.put(f"/api/v1/users/{dev_user_id}", headers=admin_headers, json={"is_active": False})
    with client.application.app_context():
        before = db.session.get(User, dev_user_id).token_version

    client.post(f"/api/v1/users/{dev_user_id}/erase", headers=admin_headers)

    with client.application.app_context():
        assert db.session.get(User, dev_user_id).token_version == before + 1


def test_erase_someone_elses_account_as_developer_is_forbidden(client, auth_headers, admin_user_id):
    r = client.post(f"/api/v1/users/{admin_user_id}/erase", headers=auth_headers)
    assert r.status_code == 404


def test_erase_someone_elses_account_as_admin(client, admin_headers, dev_user_id):
    r = client.post(f"/api/v1/users/{dev_user_id}/erase", headers=admin_headers)
    assert r.status_code == 200


def test_erasing_is_idempotent(client, admin_headers, dev_user_id):
    first = client.post(f"/api/v1/users/{dev_user_id}/erase", headers=admin_headers)
    second = client.post(f"/api/v1/users/{dev_user_id}/erase", headers=admin_headers)
    assert first.status_code == 200 and second.status_code == 200
    assert second.json == {"message": "Already erased"}


def test_erasing_the_last_active_admin_is_409(client, admin_headers, admin_user_id):
    r = client.post(f"/api/v1/users/{admin_user_id}/erase", headers=admin_headers)
    assert r.status_code == 409

    with client.application.app_context():
        admin = db.session.get(User, admin_user_id)
        assert admin.is_active is True
        assert admin.email == "admin@test.com"  # untouched by the rolled-back attempt


def test_erasing_does_not_delete_the_users_content(client, auth_headers, dev_user_id, dev_user_content):
    client.post(f"/api/v1/users/{dev_user_id}/erase", headers=auth_headers)

    with client.application.app_context():
        from src.models.task import Task

        task = db.session.get(Task, dev_user_content["task_id"])
        assert task is not None
        assert task.creator_id == dev_user_id  # still attributed, not orphaned or deleted
