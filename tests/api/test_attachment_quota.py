"""One account must not fill the storage: uploads add up against ATTACHMENT_QUOTA_BYTES per user, and the
upload route has its own hourly budget on top of the general per-user limit."""

import io
from unittest.mock import patch

import pytest
from flask_jwt_extended import create_access_token

from src import create_app
from src.config import TestingConfig
from src.extensions import db, limiter
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User

DELAY = "src.tasks.scan_tasks.scan_attachment.delay"
PDF = b"%PDF-1.4 fake"  # 13 bytes


def _upload(client, task_id, headers, name="a.pdf"):
    return client.post(
        f"/api/v1/tasks/{task_id}/attachments",
        data={"file": (io.BytesIO(PDF), name, "application/pdf")},
        headers=headers,
        content_type="multipart/form-data",
    )


@pytest.fixture
def task_id(app, client, auth_headers, admin_headers):
    with app.app_context():
        team = Team.query.first()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        creator = User.query.filter_by(username="testuser").first()
        task = Task(title="T", project_id=project.id, creator_id=creator.id)
        db.session.add(task)
        db.session.commit()
        return task.id


def test_uploads_stop_at_the_quota(app, client, auth_headers, task_id):
    app.config["ATTACHMENT_QUOTA_BYTES"] = 2 * len(PDF)
    with patch(DELAY):
        assert _upload(client, task_id, auth_headers, "1.pdf").status_code == 201
        assert _upload(client, task_id, auth_headers, "2.pdf").status_code == 201
        third = _upload(client, task_id, auth_headers, "3.pdf")

    assert third.status_code == 413 and "quota" in third.json["error"]


def test_a_refused_upload_stores_nothing(app, client, auth_headers, task_id):
    from src.models.attachment import Attachment

    app.config["ATTACHMENT_QUOTA_BYTES"] = len(PDF) - 1
    with patch(DELAY):
        assert _upload(client, task_id, auth_headers).status_code == 413
    with app.app_context():
        assert Attachment.query.count() == 0


def test_the_quota_is_per_user(app, client, auth_headers, admin_headers, task_id):
    app.config["ATTACHMENT_QUOTA_BYTES"] = len(PDF)
    with patch(DELAY):
        assert _upload(client, task_id, auth_headers).status_code == 201
        assert _upload(client, task_id, auth_headers, "b.pdf").status_code == 413
        assert _upload(client, task_id, admin_headers, "c.pdf").status_code == 201


def test_deleting_an_attachment_frees_the_space(app, client, auth_headers, admin_headers, task_id):
    app.config["ATTACHMENT_QUOTA_BYTES"] = len(PDF)
    with patch(DELAY):
        attachment_id = _upload(client, task_id, auth_headers).json["id"]
        assert _upload(client, task_id, auth_headers, "b.pdf").status_code == 413
        assert client.delete(f"/api/v1/attachments/{attachment_id}", headers=admin_headers).status_code == 204
        assert _upload(client, task_id, auth_headers, "b.pdf").status_code == 201


def test_the_default_quota_is_one_gibibyte(app):
    assert TestingConfig.ATTACHMENT_QUOTA_BYTES == 1024**3 and TestingConfig.ATTACHMENT_UPLOADS_PER_HOUR == 60


@pytest.fixture
def limited_app(monkeypatch):
    """Rate limiting on (memory storage) with the upload budget set to 2 an hour."""
    monkeypatch.setattr(TestingConfig, "RATELIMIT_ENABLED", True)
    monkeypatch.setattr(TestingConfig, "RATELIMIT_STORAGE_URI", "memory://")
    app = create_app("testing")
    app.config["ATTACHMENT_UPLOADS_PER_HOUR"] = 2
    limiter.reset()
    with app.app_context():
        db.create_all()
        team = Team(name="T")
        db.session.add(team)
        db.session.commit()
        users = {}
        for name in ("alice", "bob"):
            user = User(email=f"{name}@x.com", username=name, full_name=name, team_id=team.id)
            user.set_password("password123")
            db.session.add(user)
            db.session.commit()
            users[name] = user.id
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=users["alice"])
        db.session.add(task)
        db.session.commit()
        headers = {
            name: {"Authorization": f"Bearer {create_access_token(identity=str(uid), additional_claims={'tv': 0})}"}
            for name, uid in users.items()
        }
        yield app, task.id, headers
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def test_the_upload_route_has_its_own_hourly_budget_per_user(limited_app):
    app, task_id, headers = limited_app
    client = app.test_client()
    with patch(DELAY):
        codes = [_upload(client, task_id, headers["alice"], f"{n}.pdf").status_code for n in range(3)]
        bob = _upload(client, task_id, headers["bob"], "bob.pdf").status_code

    assert codes == [201, 201, 429]
    assert bob == 201  # another user's budget is separate
