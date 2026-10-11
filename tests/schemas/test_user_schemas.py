"""
D17: user-update bodies are validated by schemas. Same statuses and messages as the hand-written
checks, plus a per-field `errors` map on a 400. An admin's body is also checked for role, is_active
and team_id; anyone else's is not, and those fields are ignored.
"""

import pytest

from src.extensions import db
from src.models.team import Team
from src.models.user import User
from src.utils.validation import FULL_NAME_MAX

NOT_OBJECT = [[], "text", 5]


def _user(app, username):
    with app.app_context():
        return User.query.filter_by(username=username).first()


# ── update: any user ─────────────────────────────────────────────────────────


@pytest.fixture
def me(app, client, auth_headers):
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        return {"id": user.id, "h": auth_headers}


def _put(client, who, **body):
    return client.put(f"/api/v1/users/{who['id']}", json=body, headers=who["h"])


def test_update_changes_only_the_fields_sent(app, client, me):
    assert _put(client, me, full_name="Renamed").status_code == 200

    user = _user(app, "testuser")
    assert user.full_name == "Renamed" and user.check_password("password123")


def test_update_with_an_empty_object_changes_nothing(app, client, me):
    assert _put(client, me).status_code == 200
    assert _user(app, "testuser").full_name == "Test User"


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("password", "short", "Password must be at least 8 characters"),
        ("password", 5, "Password must be a string"),
        ("password", "x" * 73, "Password must be at most 72 bytes (bcrypt truncates beyond this)"),
        ("full_name", 5, "full_name must be a string"),
        ("full_name", "x" * (FULL_NAME_MAX + 1), f"full_name must be at most {FULL_NAME_MAX} characters"),
    ],
)
def test_update_refuses_a_bad_value(client, me, field, value, message):
    r = _put(client, me, **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}


def test_update_trims_the_name_and_accepts_null(client, me):
    assert _put(client, me, full_name="  Padded ").json["full_name"] == "Padded"
    assert _put(client, me, full_name=None).json["full_name"] is None


def test_update_password_takes_effect(client, me):
    assert _put(client, me, current_password="password123", password="a-new-password").status_code == 200

    assert (
        client.post("/api/v1/auth/login", json={"username": "testuser", "password": "a-new-password"}).status_code
        == 200
    )


# ── update: notification preferences (F2) ────────────────────────────────────


def test_update_can_opt_out_of_assignment_email(app, client, me):
    r = _put(client, me, notify_email_on_assignment=False)

    assert r.status_code == 200 and r.json["notify_email_on_assignment"] is False
    assert _user(app, "testuser").notify_email_on_assignment is False


def test_update_can_opt_out_of_comment_email(app, client, me):
    r = _put(client, me, notify_email_on_comment=False)

    assert r.status_code == 200 and r.json["notify_email_on_comment"] is False
    assert _user(app, "testuser").notify_email_on_comment is False


def test_notification_preferences_default_to_true(client, me):
    r = _put(client, me)

    assert r.json["notify_email_on_assignment"] is True
    assert r.json["notify_email_on_comment"] is True


@pytest.mark.parametrize("field", ["notify_email_on_assignment", "notify_email_on_comment"])
def test_notification_preference_must_be_a_boolean(client, me, field):
    r = _put(client, me, **{field: "yes"})

    assert r.status_code == 400 and r.json == {
        "error": f"{field} must be a boolean",
        "errors": {field: f"{field} must be a boolean"},
    }


@pytest.mark.parametrize(
    "extra", [{"role": "admin"}, {"role": "nonsense"}, {"is_active": "nope"}, {"team_id": "abc"}, {"team_id": 99999}]
)
def test_a_non_admin_cannot_change_role_status_or_team_and_those_fields_are_ignored(app, client, me, extra):
    r = _put(client, me, full_name="Renamed", **extra)

    assert r.status_code == 200  # ignored, not refused: it was never checked for a non-admin
    user = _user(app, "testuser")
    assert (user.role, user.is_active) == ("developer", True) and user.full_name == "Renamed"
    assert user.team_id is not None


@pytest.mark.usefixtures("admin_headers")  # creates the admin account this test updates; no request uses it
def test_a_user_cannot_update_someone_else_whatever_the_body(client, me, app):
    other_id = _user(app, "adminuser").id

    assert client.put(f"/api/v1/users/{other_id}", json={"full_name": 5}, headers=me["h"]).status_code == 403


@pytest.mark.parametrize("body", NOT_OBJECT)
def test_update_refuses_a_body_that_is_not_an_object(client, me, body):
    r = client.put(f"/api/v1/users/{me['id']}", json=body, headers=me["h"])

    assert r.status_code == 400 and r.json == {"error": "Request body must be a JSON object"}


# ── update: admin ────────────────────────────────────────────────────────────


@pytest.fixture
def admin(app, client, admin_headers):
    return {"id": _user(app, "adminuser").id, "h": admin_headers}


def _put_user(client, admin, target_id, **body):
    return client.put(f"/api/v1/users/{target_id}", json=body, headers=admin["h"])


def test_an_admin_can_change_role_status_and_team(app, client, admin, me):
    with app.app_context():
        other = Team(name="Other")
        db.session.add(other)
        db.session.commit()
        other_id = other.id

    r = _put_user(client, admin, me["id"], role="manager", is_active=False, team_id=other_id)

    assert r.status_code == 200
    assert (r.json["role"], r.json["is_active"], r.json["team_id"]) == ("manager", False, other_id)


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("role", "root", "Invalid role. Must be one of: admin, manager, developer"),
        ("role", None, "Invalid role. Must be one of: admin, manager, developer"),
        ("is_active", "yes", "is_active must be a boolean"),
        ("is_active", 1, "is_active must be a boolean"),
        ("team_id", "abc", "team_id must be an integer"),
        ("team_id", True, "team_id must be an integer"),
        ("full_name", 5, "full_name must be a string"),
    ],
)
def test_an_admin_update_refuses_a_bad_value(client, admin, me, field, value, message):
    r = _put_user(client, admin, me["id"], **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}


def test_an_admin_update_refuses_an_unknown_team(client, admin, me):
    r = _put_user(client, admin, me["id"], team_id=99999)

    assert r.status_code == 400 and r.json == {"error": "Team with id 99999 does not exist"}


def test_an_admin_can_clear_a_users_team(client, admin, me):
    assert _put_user(client, admin, me["id"], team_id=None).json["team_id"] is None


def test_a_bad_field_leaves_the_user_untouched(app, client, admin, me):
    r = _put_user(client, admin, me["id"], full_name="Changed", role="root")

    assert r.status_code == 400
    user = _user(app, "testuser")
    assert user.full_name == "Test User" and user.role == "developer"


def test_the_last_admin_guard_still_applies_after_validation(client, admin):
    r = _put_user(client, admin, admin["id"], role="developer")

    assert r.status_code == 409 and r.json == {"error": "Cannot remove the last active admin"}
