"""
D17: task and comment bodies are validated by schemas. The status codes and messages are the ones
the hand-written checks gave; a failure also carries a per-field `errors` map.
"""

import pytest

from src.extensions import db
from src.models.audit_log import AuditLog
from src.models.comment import Comment
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.utils.validation import COMMENT_MAX


@pytest.fixture
def world(app, client, admin_headers):
    """An admin, a team, a project, a task, and a developer of another team."""
    with app.app_context():
        team = Team.query.first()
        admin = User.query.filter_by(username="adminuser").first()
        project = Project(name="P", team_id=team.id)
        other_team = Team(name="Other")
        db.session.add_all([project, other_team])
        db.session.commit()
        task = Task(title="Original", description="keep me", project_id=project.id, creator_id=admin.id)
        outsider = User(email="out@x.com", username="outsider", full_name="Out", team_id=other_team.id)
        outsider.set_password("password123")
        db.session.add_all([task, outsider])
        db.session.commit()
        ids = {"project": project.id, "task": task.id, "admin": admin.id}
    login = client.post("/api/v1/auth/login", json={"username": "outsider", "password": "password123"})
    return {**ids, "h": admin_headers, "outsider": {"Authorization": f'Bearer {login.json["access_token"]}'}}


def _create(client, w, **body):
    return client.post("/api/v1/tasks", json={"title": "T", "project_id": w["project"], **body}, headers=w["h"])


def _update(client, w, headers=None, **body):
    return client.put(f"/api/v1/tasks/{w['task']}", json=body, headers=headers or w["h"])


def _task(app, w):
    with app.app_context():
        return db.session.get(Task, w["task"])


# ── create ───────────────────────────────────────────────────────────────────


def test_create_reports_every_missing_field_at_once(client, world):
    r = client.post("/api/v1/tasks", json={}, headers=world["h"])

    assert r.status_code == 400
    assert r.json["error"] == "Missing required fields: title, project_id"
    assert set(r.json["errors"]) == {"title", "project_id"}


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("title", 5, "title must be a string"),
        ("title", "  ", "title must not be empty"),
        ("description", {"a": 1}, "description must be a string"),
        ("priority", "urgent", "Invalid priority. Must be one of: low, medium, high, critical"),
        ("status", "later", "Invalid status. Must be one of: todo, in_progress, in_review, done"),
        ("priority", None, "Invalid priority. Must be one of: low, medium, high, critical"),
        ("project_id", "abc", "project_id must be an integer"),
        ("project_id", 1.9, "project_id must be an integer"),
        ("assignee_id", True, "assignee_id must be an integer"),
        ("due_date", "tomorrow", "due_date must be a valid ISO-8601 datetime (e.g. 2026-01-31T14:30:00Z)"),
        ("due_date", "", "due_date must be a valid ISO-8601 datetime (e.g. 2026-01-31T14:30:00Z)"),
        ("due_date", 5, "due_date must be an ISO-8601 datetime string"),
    ],
)
def test_create_refuses_a_bad_value_and_saves_nothing(app, client, world, field, value, message):
    r = _create(client, world, **{field: value})

    assert r.status_code == 400
    assert r.json == {"error": message, "errors": {field: message}}
    with app.app_context():
        assert Task.query.count() == 1  # only the fixture's


def test_create_refuses_an_unknown_project_or_assignee(client, world):
    assert _create(client, world, project_id=99999).json == {"error": "project_id 99999 does not exist"}
    assert _create(client, world, assignee_id=99999).json == {
        "error": "assignee_id must be an active member of the project's team"
    }


def test_create_applies_the_defaults(client, world):
    r = _create(client, world)

    assert r.status_code == 201
    assert (r.json["priority"], r.json["status"], r.json["description"]) == ("medium", "todo", "")
    assert r.json["due_date"] is None and r.json["assignee"] is None


def test_create_accepts_null_where_it_always_did(client, world):
    r = _create(client, world, description=None, assignee_id=None, due_date=None)

    assert r.status_code == 201 and r.json["description"] is None


def test_create_trims_the_title_and_keeps_the_description_as_sent(client, world):
    r = _create(client, world, title="  Padded  ", description="  as sent  ")

    assert r.json["title"] == "Padded" and r.json["description"] == "  as sent  "


def test_create_ignores_fields_it_does_not_know(client, world):
    r = _create(client, world, creator_id=999, id=999, completed_at="2020-01-01T00:00:00Z")

    assert r.status_code == 201 and r.json["id"] != 999 and r.json["creator"]["id"] == world["admin"]
    assert r.json["completed_at"] is None


def test_create_reads_a_due_date_with_an_offset_as_utc(client, world):
    r = _create(client, world, due_date="2026-01-31T14:30:00+02:00")

    assert r.json["due_date"].startswith("2026-01-31T12:30:00")


@pytest.mark.parametrize("body", [[], "text", 5])
def test_create_refuses_a_body_that_is_not_an_object(client, world, body):
    r = client.post("/api/v1/tasks", json=body, headers=world["h"])

    assert r.status_code == 400 and r.json == {"error": "Request body must be a JSON object"}


def test_create_in_another_teams_project_is_still_403(client, world):
    r = client.post("/api/v1/tasks", json={"title": "T", "project_id": world["project"]}, headers=world["outsider"])

    assert r.status_code == 403


# ── update ───────────────────────────────────────────────────────────────────


def test_update_changes_only_the_fields_sent(app, client, world):
    assert _update(client, world, title="New").status_code == 200

    task = _task(app, world)
    assert task.title == "New" and task.description == "keep me"
    assert (task.status, task.priority) == ("todo", "medium")  # not reset to the create defaults


def test_update_with_an_empty_object_changes_nothing(app, client, world):
    assert _update(client, world).status_code == 200
    assert _task(app, world).title == "Original"


@pytest.mark.parametrize(
    "field, value, message",
    [
        ("title", "", "title must not be empty"),
        ("title", 7, "title must be a string"),
        ("status", "later", "Invalid status. Must be one of: todo, in_progress, in_review, done"),
        ("priority", "urgent", "Invalid priority. Must be one of: low, medium, high, critical"),
        ("assignee_id", "abc", "assignee_id must be an integer"),
        ("due_date", "tomorrow", "due_date must be a valid ISO-8601 datetime (e.g. 2026-01-31T14:30:00Z)"),
        ("due_date", "", "due_date must be a valid ISO-8601 datetime (e.g. 2026-01-31T14:30:00Z)"),
    ],
)
def test_update_refuses_a_bad_value(client, world, field, value, message):
    r = _update(client, world, **{field: value})

    assert r.status_code == 400 and r.json == {"error": message, "errors": {field: message}}


def test_a_bad_field_late_in_the_body_leaves_the_task_untouched(app, client, world):
    r = _update(client, world, title="Changed", description="Changed", status="later")

    assert r.status_code == 400
    task = _task(app, world)
    assert task.title == "Original" and task.description == "keep me"
    with app.app_context():
        assert AuditLog.query.filter_by(entity_type="task", action="updated").count() == 0


def test_update_refuses_an_unknown_assignee(client, world):
    assert _update(client, world, assignee_id=99999).json == {
        "error": "assignee_id must be an active member of the project's team"
    }


def test_update_sets_the_due_date_and_the_assignee(app, client, world):
    r = _update(client, world, due_date="2026-01-31T14:30:00+02:00", assignee_id=str(world["admin"]))

    assert r.status_code == 200 and r.json["due_date"].startswith("2026-01-31T12:30:00")
    assert r.json["assignee"]["id"] == world["admin"]  # a numeric string is accepted, as before
    assert _task(app, world).assignee_id == world["admin"]


def test_update_null_clears_the_due_date_and_the_assignee(app, client, world):
    _update(client, world, due_date="2026-01-31T14:30:00Z", assignee_id=world["admin"])

    r = _update(client, world, due_date=None, assignee_id=None)

    assert r.status_code == 200 and r.json["due_date"] is None and r.json["assignee"] is None


def test_update_completing_a_task_stamps_completed_at(client, world):
    _update(client, world, status="in_progress")
    _update(client, world, status="in_review")
    assert _update(client, world, status="done").json["completed_at"] is not None


def test_update_authorization_comes_before_validation(client, world):
    """A caller with no access learns nothing about the body, not even that it is invalid."""
    r = _update(client, world, headers=world["outsider"], status="later")

    assert r.status_code == 404


@pytest.mark.parametrize("body", [[], "text", 5])
def test_update_refuses_a_body_that_is_not_an_object(client, world, body):
    r = client.put(f"/api/v1/tasks/{world['task']}", json=body, headers=world["h"])

    assert r.status_code == 400 and r.json == {"error": "Request body must be a JSON object"}


# ── comments ─────────────────────────────────────────────────────────────────


def _comment(client, w, headers=None, **body):
    return client.post(f"/api/v1/tasks/{w['task']}/comments", json=body, headers=headers or w["h"])


def test_a_comment_requires_content(client, world):
    r = _comment(client, world)

    assert r.status_code == 400
    assert r.json == {"error": "Missing required fields: content", "errors": {"content": "Missing required field"}}


@pytest.mark.parametrize(
    "content, message",
    [
        (5, "content must be a string"),
        (None, "content must be a string"),
        ("   ", "content must not be empty"),
        ("x" * (COMMENT_MAX + 1), f"content must be at most {COMMENT_MAX} characters"),
    ],
)
def test_a_bad_comment_is_refused_and_not_saved(app, client, world, content, message):
    r = _comment(client, world, content=content)

    assert r.status_code == 400 and r.json["error"] == message and r.json["errors"] == {"content": message}
    with app.app_context():
        assert Comment.query.count() == 0


def test_a_comment_is_stored_exactly_as_sent(client, world):
    r = _comment(client, world, content="  line one\n  line two  ")

    assert r.status_code == 201 and r.json["content"] == "  line one\n  line two  "


def test_a_comment_on_a_task_the_caller_cannot_see_is_404_before_validation(client, world):
    assert _comment(client, world, headers=world["outsider"], content=5).status_code == 404
