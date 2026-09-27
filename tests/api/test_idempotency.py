"""
G6: Idempotency-Key on POST /tasks and POST /projects. A retry with the same key and the same
body replays the first response (same status, same body, no second row); the same key with a
different body is a 409; a request with no key is unaffected.
"""

import pytest

from src import extensions
from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.user import User


def _wipe(*keys):
    if keys:
        extensions.redis_client.delete(*keys)


@pytest.fixture
def project_id(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="Test Project", team_id=user.team_id)
        db.session.add(project)
        db.session.commit()
        return project.id


@pytest.fixture
def user_id(client, auth_headers):
    with client.application.app_context():
        return User.query.filter_by(username="testuser").first().id


def test_retrying_a_task_create_with_the_same_key_and_body_creates_only_one_task(
    app, client, auth_headers, project_id, user_id
):
    key = f"idempotency:{user_id}:POST /tasks:retry-task-1"
    _wipe(key)
    body = {"title": "Only once", "project_id": project_id}

    first = client.post("/api/v1/tasks", json=body, headers={**auth_headers, "Idempotency-Key": "retry-task-1"})
    second = client.post("/api/v1/tasks", json=body, headers={**auth_headers, "Idempotency-Key": "retry-task-1"})

    assert first.status_code == 201 and second.status_code == 201
    assert first.json == second.json  # the exact same response, not a second created row

    with app.app_context():
        assert Task.query.filter_by(title="Only once").count() == 1

    _wipe(key)


def test_the_same_key_with_a_different_body_is_a_409(client, auth_headers, project_id, user_id):
    key = f"idempotency:{user_id}:POST /tasks:retry-task-2"
    _wipe(key)

    first = client.post(
        "/api/v1/tasks",
        json={"title": "First", "project_id": project_id},
        headers={**auth_headers, "Idempotency-Key": "retry-task-2"},
    )
    second = client.post(
        "/api/v1/tasks",
        json={"title": "Different", "project_id": project_id},
        headers={**auth_headers, "Idempotency-Key": "retry-task-2"},
    )

    assert first.status_code == 201 and second.status_code == 409

    _wipe(key)


def test_no_key_is_unaffected_and_creates_a_task_each_time(client, auth_headers, project_id):
    body = {"title": "No key", "project_id": project_id}

    first = client.post("/api/v1/tasks", json=body, headers=auth_headers)
    second = client.post("/api/v1/tasks", json=body, headers=auth_headers)

    assert first.status_code == 201 and second.status_code == 201
    assert first.json["id"] != second.json["id"]


def test_a_different_user_with_the_same_key_is_not_replayed(
    app, client, auth_headers, manager_headers, project_id, user_id
):
    """Idempotency-Key is scoped per user: two different clients could pick the same key by
    coincidence and must not see each other's response."""
    with app.app_context():
        manager_id = User.query.filter_by(username="manageruser").first().id
    dev_key = f"idempotency:{user_id}:POST /tasks:shared-key"
    mgr_key = f"idempotency:{manager_id}:POST /tasks:shared-key"
    _wipe(dev_key, mgr_key)

    dev_body = {"title": "Dev task", "project_id": project_id}
    mgr_body = {"title": "Manager task", "project_id": project_id}

    dev_resp = client.post("/api/v1/tasks", json=dev_body, headers={**auth_headers, "Idempotency-Key": "shared-key"})
    mgr_resp = client.post(
        "/api/v1/tasks", json=mgr_body, headers={**manager_headers, "Idempotency-Key": "shared-key"}
    )

    assert dev_resp.status_code == 201 and mgr_resp.status_code == 201
    assert dev_resp.json["id"] != mgr_resp.json["id"]

    _wipe(dev_key, mgr_key)


def test_retrying_a_project_create_with_the_same_key_and_body_creates_only_one_project(
    app, client, manager_headers, auth_headers
):
    with app.app_context():
        team_id = User.query.filter_by(username="testuser").first().team_id
        manager_id = User.query.filter_by(username="manageruser").first().id
    key = f"idempotency:{manager_id}:POST /projects:retry-p-1"
    _wipe(key)
    body = {"name": "Only once project", "team_id": team_id}

    first = client.post("/api/v1/projects", json=body, headers={**manager_headers, "Idempotency-Key": "retry-p-1"})
    second = client.post("/api/v1/projects", json=body, headers={**manager_headers, "Idempotency-Key": "retry-p-1"})

    assert first.status_code == 201 and second.status_code == 201
    assert first.json == second.json

    with app.app_context():
        assert Project.query.filter_by(name="Only once project").count() == 1

    _wipe(key)
