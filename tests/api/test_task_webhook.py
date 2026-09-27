"""G2: task assignment also queues the one webhook path, after commit, same as the email."""

from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.user import User

DELAY_WEBHOOK = "src.tasks.webhook_tasks.deliver_webhook.delay"
DELAY_ASSIGN = "src.tasks.email_tasks.send_task_assignment_email.delay"


@pytest.fixture
def project_id(client, auth_headers):
    with client.application.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=user.team_id)
        db.session.add(project)
        db.session.commit()
        return project.id


@pytest.fixture
def assignee_id(client, auth_headers):
    with client.application.app_context():
        return User.query.filter_by(username="testuser").first().id


def test_creating_an_assigned_task_queues_the_webhook(client, auth_headers, project_id, assignee_id):
    with patch(DELAY_ASSIGN), patch(DELAY_WEBHOOK) as mock_webhook:
        r = client.post(
            "/api/v1/tasks",
            headers=auth_headers,
            json={"title": "T", "project_id": project_id, "assignee_id": assignee_id},
        )
    assert r.status_code == 201
    mock_webhook.assert_called_once()
    event, payload = mock_webhook.call_args[0]
    assert event == "task.assigned" and payload["task_id"] == r.json["id"] and payload["assignee_id"] == assignee_id


def test_creating_an_unassigned_task_does_not_queue_the_webhook(client, auth_headers, project_id):
    with patch(DELAY_WEBHOOK) as mock_webhook:
        r = client.post("/api/v1/tasks", headers=auth_headers, json={"title": "T", "project_id": project_id})
    assert r.status_code == 201
    mock_webhook.assert_not_called()


def test_a_broker_failure_does_not_turn_a_saved_assignment_into_an_error(client, auth_headers, project_id, assignee_id):
    with (
        patch(DELAY_ASSIGN),
        patch(DELAY_WEBHOOK, side_effect=ConnectionError("broker down")),
    ):
        r = client.post(
            "/api/v1/tasks",
            headers=auth_headers,
            json={"title": "T", "project_id": project_id, "assignee_id": assignee_id},
        )
    assert r.status_code == 201  # the task was still created and saved
