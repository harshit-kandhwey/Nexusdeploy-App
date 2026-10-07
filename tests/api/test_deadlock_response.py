"""A database transaction aborted to resolve a deadlock or a serialization failure is a retryable 409, not a 500.
Any other database error stays a 500. (The real two-transaction case is in test_parent_concurrency.py.)"""

from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.user import User


class _Orig(Exception):
    def __init__(self, pgcode):
        super().__init__("database error")
        self.pgcode = pgcode


@pytest.fixture
def task_id(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=user.team_id)
        db.session.add(project)
        db.session.flush()
        task = Task(title="T", project_id=project.id, creator_id=user.id)
        db.session.add(task)
        db.session.commit()
        return task.id


def _put_failing_with(client, headers, task_id, pgcode):
    client.application.config["PROPAGATE_EXCEPTIONS"] = False
    error = OperationalError("UPDATE tasks ...", {}, _Orig(pgcode))
    with patch("src.api.v1.tasks.validate_status_transition", side_effect=error):
        return client.put(f"/api/v1/tasks/{task_id}", headers=headers, json={"status": "in_progress"})


@pytest.mark.parametrize("pgcode", ["40P01", "40001"])
def test_a_deadlock_or_serialization_failure_is_a_409_with_retry_after(client, auth_headers, task_id, pgcode):
    r = _put_failing_with(client, auth_headers, task_id, pgcode)
    assert r.status_code == 409
    assert "retry" in r.get_json()["error"].lower()
    assert r.headers["Retry-After"] == "1"


def test_any_other_operational_error_is_still_a_500(client, auth_headers, task_id):
    r = _put_failing_with(client, auth_headers, task_id, "08006")
    assert r.status_code == 500 and r.get_json() == {"error": "Internal server error"}


def test_the_session_is_usable_after_the_409(client, auth_headers, task_id):
    _put_failing_with(client, auth_headers, task_id, "40P01")
    assert client.get(f"/api/v1/tasks/{task_id}", headers=auth_headers).status_code == 200
