"""An inactive user cannot be assigned a task (create, update, import), and the due-date digests list only
tasks on the recipient's current team, so a legacy assignment left by a team move leaks nothing."""

import csv
import io
from datetime import timedelta
from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.notification import Notification
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.types import utcnow
from src.models.user import User
from src.tasks.scheduled_tasks import flag_overdue_tasks, send_due_soon_digest

GET_EMAIL_BACKEND = "src.services.notifications.get_email_backend"


@pytest.fixture
def world(app, client):
    with app.app_context():
        team, other = Team(name="Alpha"), Team(name="Beta")
        db.session.add_all([team, other])
        db.session.commit()
        manager = User(email="m@x.com", username="mgr", full_name="M", role="manager", team_id=team.id)
        manager.set_password("password123")
        gone = User(email="gone@x.com", username="gone", full_name="G", team_id=team.id, is_active=False)
        gone.set_password("password123")
        db.session.add_all([manager, gone])
        db.session.commit()
        project = Project(name="P", team_id=team.id)
        other_project = Project(name="Q", team_id=other.id)
        db.session.add_all([project, other_project])
        db.session.commit()
        ids = {"gone": gone.id, "project": project.id, "other_project": other_project.id, "manager": manager.id}
    login = client.post("/api/v1/auth/login", json={"username": "mgr", "password": "password123"})
    return {"h": {"Authorization": f"Bearer {login.json['access_token']}"}, "ids": ids}


def test_creating_a_task_for_an_inactive_assignee_is_refused(client, world):
    r = client.post(
        "/api/v1/tasks",
        headers=world["h"],
        json={"title": "T", "project_id": world["ids"]["project"], "assignee_id": world["ids"]["gone"]},
    )
    assert r.status_code == 400
    assert "active" in r.get_json()["error"]


def test_assigning_an_existing_task_to_an_inactive_user_is_refused(app, client, world):
    created = client.post(
        "/api/v1/tasks", headers=world["h"], json={"title": "T", "project_id": world["ids"]["project"]}
    )
    r = client.put(
        f"/api/v1/tasks/{created.json['id']}", headers=world["h"], json={"assignee_id": world["ids"]["gone"]}
    )
    assert r.status_code == 400


def test_importing_a_row_with_an_inactive_assignee_is_a_row_error(client, world):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["title", "project_id", "assignee_id"])
    writer.writeheader()
    writer.writerow({"title": "Imp", "project_id": world["ids"]["project"], "assignee_id": world["ids"]["gone"]})
    file_field = (io.BytesIO(out.getvalue().encode()), "tasks.csv")
    r = client.post(
        "/api/v1/tasks/import", headers=world["h"], data={"file": file_field}, content_type="multipart/form-data"
    )
    assert r.status_code == 200
    assert r.json["created_count"] == 0 and r.json["error_count"] == 1


@pytest.mark.parametrize(
    "digest, due_offset", [(flag_overdue_tasks, timedelta(days=-1)), (send_due_soon_digest, timedelta(hours=1))]
)
def test_a_digest_lists_only_tasks_on_the_recipients_current_team(app, world, digest, due_offset):
    with app.app_context():
        moved = db.session.get(User, world["ids"]["manager"])
        # A legacy assignment: the task belongs to the other team's project but is still assigned to this user.
        db.session.add(
            Task(
                title="Other team secret",
                project_id=world["ids"]["other_project"],
                creator_id=moved.id,
                assignee_id=moved.id,
                due_date=utcnow() + due_offset,
            )
        )
        db.session.commit()
        with patch(GET_EMAIL_BACKEND) as backend:
            digest()
        assert backend.return_value.send.call_count == 0
        assert Notification.query.filter_by(user_id=moved.id).count() == 0
