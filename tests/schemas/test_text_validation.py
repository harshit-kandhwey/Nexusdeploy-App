"""
D4: free-text fields are validated on create and update. Bad input is a 400 that names the field,
never a 500 (a list or dict), and never silently stored (a number, blank text, or text longer than
the column).
"""

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.utils.validation import (
    COMMENT_MAX,
    DESCRIPTION_MAX,
    FULL_NAME_MAX,
    PROJECT_NAME_MAX,
    TEAM_NAME_MAX,
    TITLE_MAX,
    ValidationError,
    validate_text,
)

# ── the helper ───────────────────────────────────────────────────────────────


def test_validate_text_trims_and_returns():
    assert validate_text("  hello  ", "title", 10) == "hello"
    assert validate_text("  hello  ", "title", 10, strip=False) == "  hello  "


def test_validate_text_accepts_exactly_the_maximum():
    assert validate_text("x" * 10, "title", 10) == "x" * 10


@pytest.mark.parametrize("bad", [123, 1.5, True, [], ["x"], {}, {"a": 1}, b"bytes", None])
def test_validate_text_rejects_non_strings(bad):
    with pytest.raises(ValidationError, match="title must be a string"):
        validate_text(bad, "title", 10)


@pytest.mark.parametrize("blank", ["", "   ", "\n\t "])
def test_validate_text_rejects_blank_when_required(blank):
    with pytest.raises(ValidationError, match="title must not be empty"):
        validate_text(blank, "title", 10)


def test_validate_text_allows_blank_when_optional():
    assert validate_text("   ", "description", 10, required=False) == ""


def test_validate_text_null_only_when_allowed():
    assert validate_text(None, "description", 10, required=False, allow_null=True) is None


def test_validate_text_length_is_measured_after_trimming():
    assert validate_text("  " + "x" * 10 + "  ", "title", 10) == "x" * 10
    with pytest.raises(ValidationError, match="at most 10 characters"):
        validate_text("x" * 11, "title", 10)


# ── the endpoints ────────────────────────────────────────────────────────────


@pytest.fixture
def world(app, client, admin_headers):
    """An admin, a team, a project and a task."""
    with app.app_context():
        team = Team.query.first()
        admin = User.query.filter_by(username="adminuser").first()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=admin.id)
        db.session.add(task)
        db.session.commit()
        return {"team": team.id, "project": project.id, "task": task.id, "admin": admin.id, "h": admin_headers}


def _endpoints(w):
    """(label, method, path, body-builder, field, max length, required)"""
    return [
        (
            "task create title",
            "POST",
            "/tasks",
            lambda v: {"title": v, "project_id": w["project"]},
            "title",
            TITLE_MAX,
            True,
        ),
        ("task update title", "PUT", f"/tasks/{w['task']}", lambda v: {"title": v}, "title", TITLE_MAX, True),
        (
            "task create description",
            "POST",
            "/tasks",
            lambda v: {"title": "ok", "project_id": w["project"], "description": v},
            "description",
            DESCRIPTION_MAX,
            False,
        ),
        (
            "task update description",
            "PUT",
            f"/tasks/{w['task']}",
            lambda v: {"description": v},
            "description",
            DESCRIPTION_MAX,
            False,
        ),
        (
            "project create name",
            "POST",
            "/projects",
            lambda v: {"name": v, "team_id": w["team"]},
            "name",
            PROJECT_NAME_MAX,
            True,
        ),
        (
            "project update name",
            "PUT",
            f"/projects/{w['project']}",
            lambda v: {"name": v},
            "name",
            PROJECT_NAME_MAX,
            True,
        ),
        (
            "project create description",
            "POST",
            "/projects",
            lambda v: {"name": "ok", "team_id": w["team"], "description": v},
            "description",
            DESCRIPTION_MAX,
            False,
        ),
        ("team create name", "POST", "/teams", lambda v: {"name": v}, "name", TEAM_NAME_MAX, True),
        ("team update name", "PUT", f"/teams/{w['team']}", lambda v: {"name": v}, "name", TEAM_NAME_MAX, True),
        (
            "team create description",
            "POST",
            "/teams",
            lambda v: {"name": "Zed", "description": v},
            "description",
            DESCRIPTION_MAX,
            False,
        ),
        (
            "user update full_name",
            "PUT",
            f"/users/{w['admin']}",
            lambda v: {"full_name": v},
            "full_name",
            FULL_NAME_MAX,
            False,
        ),
        (
            "register full_name",
            "POST",
            "/auth/register",
            lambda v: {"email": "n@x.com", "username": "newbie", "password": "password123", "full_name": v},
            "full_name",
            FULL_NAME_MAX,
            False,
        ),
        (
            "comment content",
            "POST",
            f"/tasks/{w['task']}/comments",
            lambda v: {"content": v},
            "content",
            COMMENT_MAX,
            True,
        ),
    ]


NOT_STRINGS = [123, True, ["x"], {"a": 1}]


def _send(client, w, method, path, body):
    return client.open(f"/api/v1{path}", method=method, json=body, headers=w["h"])


def test_non_string_values_are_a_400_naming_the_field(client, world):
    for label, method, path, body, field, _, _ in _endpoints(world):
        for bad in NOT_STRINGS:
            r = _send(client, world, method, path, body(bad))
            assert r.status_code == 400, f"{label}: {bad!r} gave {r.status_code}"
            assert field in r.json["error"], f"{label}: {r.json}"


def test_required_fields_reject_blank_and_null(client, world):
    for label, method, path, body, field, _, required in _endpoints(world):
        if not required:
            continue
        for bad in ("", "   ", None):
            r = _send(client, world, method, path, body(bad))
            assert r.status_code == 400, f"{label}: {bad!r} gave {r.status_code}"


def test_too_long_is_a_400_naming_the_limit(client, world):
    for label, method, path, body, field, limit, _ in _endpoints(world):
        too_long = _send(client, world, method, path, body("x" * (limit + 1)))
        assert too_long.status_code == 400, f"{label}: {too_long.status_code}"
        assert str(limit) in too_long.json["error"], label


def test_exactly_the_limit_is_accepted(client, world):
    accepted = {}
    for index, (label, method, path, body, field, limit, _) in enumerate(_endpoints(world)):
        # A different letter per endpoint, so the unique team name does not collide with itself.
        r = _send(client, world, method, path, body(chr(ord("a") + index) * limit))
        accepted[label] = r.status_code
    # 202: a registration request is accepted; the account is created when its emailed link is used
    assert all(code in (200, 201, 202) for code in accepted.values()), accepted


def test_stored_titles_and_names_are_trimmed(app, client, world):
    r = _send(client, world, "POST", "/tasks", {"title": "  padded  ", "project_id": world["project"]})

    assert r.status_code == 201 and r.json["title"] == "padded"


def test_optional_fields_may_be_blank_or_null(client, world):
    for label, method, path, body, field, _, required in _endpoints(world):
        if required:
            continue
        assert _send(client, world, method, path, body("")).status_code in (200, 201, 202), label
        allowed = (200, 201, 202)
        if label == "team create description":
            # The one repeat that conflicts: the call with "" above already created the team named "Zed".
            allowed += (409,)
        assert _send(client, world, method, path, body(None)).status_code in allowed, label


def test_a_rejected_update_changes_nothing(app, client, world):
    r = _send(client, world, "PUT", f"/tasks/{world['task']}", {"title": "new title", "description": ["bad"]})

    assert r.status_code == 400
    with app.app_context():
        assert db.session.get(Task, world["task"]).title == "T"


# ── neighbours found by the same sweep ───────────────────────────────────────


def test_task_assignee_is_compared_and_stored_as_an_integer(app, client, world):
    """ "2" and 2 are the same assignee: the second request must not look like a reassignment."""
    from unittest.mock import patch

    with patch("src.tasks.email_tasks.send_task_assignment_email.delay") as delay:
        first = _send(client, world, "PUT", f"/tasks/{world['task']}", {"assignee_id": world["admin"]})
        again = _send(client, world, "PUT", f"/tasks/{world['task']}", {"assignee_id": str(world["admin"])})

    assert first.status_code == again.status_code == 200
    assert delay.call_count == 1
    with app.app_context():
        assert db.session.get(Task, world["task"]).assignee_id == world["admin"]


def test_a_boolean_team_id_is_rejected_not_read_as_1(client, world):
    r = _send(client, world, "PUT", f"/users/{world['admin']}", {"team_id": True})

    assert r.status_code == 400 and "team_id" in r.json["error"]


@pytest.mark.parametrize("field", ["username", "password"])
@pytest.mark.parametrize("bad", [123, True, None, ["x"], {"a": 1}])
def test_login_needs_string_credentials(client, field, bad):
    body = {"username": "someone", "password": "password123"}
    body[field] = bad

    r = client.post("/api/v1/auth/login", json=body)

    assert r.status_code == 400 and "strings" in r.json["error"]


def test_login_with_a_password_longer_than_bcrypt_allows_is_a_401_not_a_500(client, auth_headers):
    r = client.post("/api/v1/auth/login", json={"username": "testuser", "password": "p" * 200})

    assert r.status_code == 401
