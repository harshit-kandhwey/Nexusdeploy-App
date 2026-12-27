"""A caller must not be able to tell a record that exists on another team from one that does not exist:
both answer with the same 404. Otherwise sequential ids can be probed to map other teams' projects, tasks,
users and keys. Role checks (a developer on an admin route) stay 403: that says nothing about the record."""

import pytest

from src.extensions import db
from src.models.api_key import ApiKey
from src.models.attachment import Attachment
from src.models.notification import Notification
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.time_entry import TimeEntry
from src.models.user import User

MISSING = 999999

# (method, path with {kind} placeholders, json body)
ROUTES = [
    ("GET", "/projects/{project}/activity", None),
    ("GET", "/projects/{project}", None),
    ("PUT", "/projects/{project}", {"name": "renamed"}),
    ("GET", "/tasks/{task}", None),
    ("GET", "/tasks/{task}/subtasks", None),
    ("PUT", "/tasks/{task}", {"title": "renamed"}),
    ("DELETE", "/tasks/{task}", None),
    ("GET", "/tasks/{task}/comments", None),
    ("POST", "/tasks/{task}/comments", {"content": "hello"}),
    ("GET", "/tasks/{task}/attachments", None),
    ("GET", "/attachments/{attachment}/download", None),
    ("DELETE", "/attachments/{attachment}", None),
    ("GET", "/tasks/{task}/watchers", None),
    ("POST", "/tasks/{task}/watch", None),
    ("DELETE", "/tasks/{task}/watch", None),
    ("GET", "/tasks/{task}/time-entries", None),
    ("POST", "/tasks/{task}/time-entries", {"minutes": 5}),
    ("PUT", "/time-entries/{entry}", {"minutes": 5}),
    ("DELETE", "/time-entries/{entry}", None),
    ("PUT", "/notifications/{notification}/read", None),
    ("DELETE", "/api-keys/{apikey}", None),
    ("GET", "/teams/{team}", None),
    ("GET", "/users/{user}", None),
    ("GET", "/users/{user}/export", None),
    ("POST", "/users/{user}/erase", None),
]


@pytest.fixture
def world(app, client):
    """A manager on team Alpha, and one record of every kind on team Beta."""
    with app.app_context():
        alpha, beta = Team(name="Alpha"), Team(name="Beta")
        db.session.add_all([alpha, beta])
        db.session.commit()
        manager = User(email="m@x.com", username="mgr", full_name="M", role="manager", team_id=alpha.id)
        manager.set_password("password123")
        other = User(email="o@x.com", username="other", full_name="O", team_id=beta.id)
        other.set_password("password123")
        db.session.add_all([manager, other])
        db.session.commit()
        project = Project(name="Beta project", team_id=beta.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="Beta task", project_id=project.id, creator_id=other.id)
        db.session.add(task)
        db.session.commit()
        attachment = Attachment(
            filename="f.txt",
            file_size=1,
            mime_type="text/plain",
            storage_key="k",
            task_id=task.id,
            uploaded_by=other.id,
        )
        note = Notification(user_id=other.id, event_type="comment_added", title="t")
        key = ApiKey(user_id=other.id, name="k", key_hash="h" * 64)
        entry = TimeEntry(task_id=task.id, user_id=other.id, minutes=10)
        db.session.add_all([attachment, note, key, entry])
        db.session.commit()
        ids = {
            "project": project.id,
            "task": task.id,
            "attachment": attachment.id,
            "entry": entry.id,
            "notification": note.id,
            "apikey": key.id,
            "team": beta.id,
            "user": other.id,
        }
    login = client.post("/api/v1/auth/login", json={"username": "mgr", "password": "password123"})
    return {"h": {"Authorization": f"Bearer {login.json['access_token']}"}, "ids": ids}


def _call(client, headers, method, template, body, ids):
    path = "/api/v1" + template.format(**ids)
    return client.open(path, method=method, headers=headers, json=body)


@pytest.mark.parametrize("method, template, body", ROUTES, ids=[f"{m} {t}" for m, t, _ in ROUTES])
def test_another_teams_record_looks_exactly_like_a_missing_one(client, world, method, template, body):
    foreign = _call(client, world["h"], method, template, body, world["ids"])
    missing = _call(client, world["h"], method, template, body, {k: MISSING for k in world["ids"]})

    assert missing.status_code == 404
    assert foreign.status_code == 404, foreign.get_json()
    assert foreign.get_json() == missing.get_json()


def test_updating_another_user_is_the_same_403_for_a_missing_id(client, world):
    """A non-admin is refused before the row is looked up, so the status does not say whether the id exists."""
    ids = world["ids"]
    foreign = _call(client, world["h"], "PUT", "/users/{user}", {"full_name": "x"}, ids)
    missing = _call(client, world["h"], "PUT", "/users/{user}", {"full_name": "x"}, {"user": MISSING})
    assert foreign.status_code == 403
    assert missing.status_code == 403
    assert foreign.get_json() == missing.get_json()


def test_an_assignee_on_another_team_reads_like_one_that_does_not_exist(client, world):
    with client.application.app_context():
        mgr = User.query.filter_by(username="mgr").first()
        project = Project(name="Alpha project", team_id=mgr.team_id)
        db.session.add(project)
        db.session.commit()
        project_id = project.id
    foreign = client.post(
        "/api/v1/tasks",
        headers=world["h"],
        json={"title": "t", "project_id": project_id, "assignee_id": world["ids"]["user"]},
    )
    missing = client.post(
        "/api/v1/tasks", headers=world["h"], json={"title": "t", "project_id": project_id, "assignee_id": MISSING}
    )
    assert foreign.status_code == missing.status_code == 400
    assert foreign.get_json() == missing.get_json()


def test_a_parent_in_another_project_reads_like_one_that_does_not_exist(client, world):
    with client.application.app_context():
        mgr = User.query.filter_by(username="mgr").first()
        project = Project(name="Alpha project", team_id=mgr.team_id)
        db.session.add(project)
        db.session.commit()
        project_id = project.id
    foreign = client.post(
        "/api/v1/tasks",
        headers=world["h"],
        json={"title": "t", "project_id": project_id, "parent_task_id": world["ids"]["task"]},
    )
    missing = client.post(
        "/api/v1/tasks", headers=world["h"], json={"title": "t", "project_id": project_id, "parent_task_id": MISSING}
    )
    assert foreign.status_code == missing.status_code == 400
    assert foreign.get_json() == missing.get_json()
