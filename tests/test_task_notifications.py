"""
D2: the assignment email is queued only after the change is committed, never for a change that was
not saved, and a broker failure cannot turn a saved change into an error.
"""

import logging
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from src.extensions import db
from src.models.comment import Comment
from src.models.project import Project
from src.models.task import Task
from src.models.user import User
from src.tasks.email_tasks import send_task_assignment_email

DELAY_ASSIGN = "src.tasks.email_tasks.send_task_assignment_email.delay"
DELAY_COMMENT = "src.tasks.email_tasks.send_comment_notification.delay"


@pytest.fixture(autouse=True)
def app_logging_enabled(app):
    # migrations/env.py runs logging.config.fileConfig, which disables loggers that already
    # exist (app.logger among them) for the rest of the process once any test has migrated.
    app.logger.disabled = False


@pytest.fixture
def me(client, auth_headers):
    return client.get("/api/v1/auth/me", headers=auth_headers).json["id"]


@pytest.fixture
def project_id(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=user.team_id)
        db.session.add(project)
        db.session.commit()
        return project.id


@pytest.fixture
def unassigned_task(client, auth_headers, project_id):
    with patch(DELAY_ASSIGN):
        r = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id})
    assert r.status_code == 201
    return r.json["id"]


@contextmanager
def recorded_events(delay_target):
    """Yield the ordered list of 'commit' and 'queued' events."""
    events = []

    def on_commit(session):
        events.append("commit")

    event.listen(Session, "after_commit", on_commit)
    try:
        with patch(delay_target, side_effect=lambda *a, **k: events.append("queued")):
            yield events
    finally:
        event.remove(Session, "after_commit", on_commit)


# ── ordering ─────────────────────────────────────────────────────────────────


def test_update_queues_the_email_after_the_commit(client, auth_headers, unassigned_task, me):
    with recorded_events(DELAY_ASSIGN) as events:
        r = client.put(f"/api/v1/tasks/{unassigned_task}", headers=auth_headers, json={"assignee_id": me})

    assert r.status_code == 200
    assert events.count("queued") == 1
    assert events.index("queued") > max(i for i, e in enumerate(events) if e == "commit")


def test_create_queues_the_email_after_the_commit(client, auth_headers, project_id, me):
    with recorded_events(DELAY_ASSIGN) as events:
        r = client.post(
            "/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id, "assignee_id": me}
        )

    assert r.status_code == 201
    assert events == ["commit", "queued"]


def test_a_failed_commit_queues_nothing_on_update(app, client, auth_headers, unassigned_task, me):
    with (
        patch(DELAY_ASSIGN) as delay,
        patch.object(db.session, "commit", side_effect=OperationalError("COMMIT", {}, Exception("connection lost"))),
    ):
        # The testing config propagates exceptions instead of rendering the 500 page.
        with pytest.raises(OperationalError):
            client.put(f"/api/v1/tasks/{unassigned_task}", headers=auth_headers, json={"assignee_id": me})

    delay.assert_not_called()


def test_a_failed_commit_queues_nothing_on_create(client, auth_headers, project_id, me):
    with (
        patch(DELAY_ASSIGN) as delay,
        patch.object(db.session, "commit", side_effect=OperationalError("COMMIT", {}, Exception("connection lost"))),
    ):
        with pytest.raises(OperationalError):
            client.post(
                "/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id, "assignee_id": me}
            )

    delay.assert_not_called()


def test_no_email_when_the_assignee_did_not_change(client, auth_headers, unassigned_task, me):
    with patch(DELAY_ASSIGN):
        client.put(f"/api/v1/tasks/{unassigned_task}", headers=auth_headers, json={"assignee_id": me})
    with patch(DELAY_ASSIGN) as delay:
        client.put(f"/api/v1/tasks/{unassigned_task}", headers=auth_headers, json={"assignee_id": me, "title": "New"})
        client.put(f"/api/v1/tasks/{unassigned_task}", headers=auth_headers, json={"assignee_id": None})

    delay.assert_not_called()


# ── broker failure ───────────────────────────────────────────────────────────


def test_a_broker_failure_does_not_fail_a_saved_update(app, client, auth_headers, unassigned_task, me, caplog):
    with patch(DELAY_ASSIGN, side_effect=ConnectionError("broker down")), caplog.at_level(logging.ERROR):
        r = client.put(f"/api/v1/tasks/{unassigned_task}", headers=auth_headers, json={"assignee_id": me})

    assert r.status_code == 200
    assert "Could not queue the assignment email" in caplog.text
    with app.app_context():
        assert db.session.get(Task, unassigned_task).assignee_id == me


def test_a_broker_failure_does_not_fail_a_saved_create(app, client, auth_headers, project_id, me):
    with patch(DELAY_ASSIGN, side_effect=ConnectionError("broker down")):
        r = client.post(
            "/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id, "assignee_id": me}
        )

    assert r.status_code == 201


def test_a_broker_failure_does_not_fail_a_saved_comment(app, client, auth_headers, project_id, me, admin_headers):
    with patch(DELAY_ASSIGN):
        task = client.post(
            "/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id, "assignee_id": me}
        ).json
    with patch(DELAY_COMMENT, side_effect=ConnectionError("broker down")):
        r = client.post(f"/api/v1/tasks/{task['id']}/comments", headers=admin_headers, json={"content": "hello"})

    assert r.status_code == 201
    with app.app_context():
        assert Comment.query.filter_by(task_id=task["id"]).count() == 1


# ── the task itself ──────────────────────────────────────────────────────────


def test_the_email_task_skips_a_task_that_was_reassigned_since(app, caplog):
    with app.app_context():
        from src.models.team import Team

        team = Team(name="T2")
        db.session.add(team)
        db.session.commit()
        old, new = (User(email=f"{n}@x.com", username=n, full_name=n, team_id=team.id) for n in ("old", "new"))
        for u in (old, new):
            u.set_password("password123")
            db.session.add(u)
        db.session.commit()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="Reassigned", project_id=project.id, creator_id=old.id, assignee_id=new.id)
        db.session.add(task)
        db.session.commit()

        with caplog.at_level(logging.INFO):
            stale = send_task_assignment_email(task.id, old.id)  # queued when `old` was the assignee
            current = send_task_assignment_email(task.id, new.id)

        assert stale is None
        assert "no longer assigned" in caplog.text
        assert f"user_id={new.id}" in current
