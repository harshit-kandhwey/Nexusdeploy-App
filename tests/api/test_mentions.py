"""G4: @mentions in a comment notify the mentioned, same-team users."""

from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User

DELAY_COMMENT = "src.tasks.email_tasks.send_comment_notification.delay"
DELAY_MENTION = "src.tasks.email_tasks.send_mention_notification.delay"


@pytest.fixture
def world(app, client):
    with app.app_context():
        team, other_team = Team(name="Alpha"), Team(name="Beta")
        db.session.add_all([team, other_team])
        db.session.commit()

        dev = User(email="dev@x.com", username="dev", full_name="Dev", role="developer", team_id=team.id)
        dev.set_password("password123")
        alice = User(email="alice@x.com", username="alice", full_name="Alice", role="developer", team_id=team.id)
        alice.set_password("password123")
        outsider = User(
            email="out@x.com", username="outsider", full_name="Outsider", role="developer", team_id=other_team.id
        )
        outsider.set_password("password123")
        db.session.add_all([dev, alice, outsider])
        db.session.commit()

        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=dev.id)
        db.session.add(task)
        db.session.commit()

        ids = {"task_id": task.id, "alice_id": alice.id}

    def login(username):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
        return {"Authorization": f"Bearer {r.json['access_token']}"}

    return {"dev": login("dev"), "ids": ids}


def test_mentioning_a_team_member_notifies_them(client, world):
    with patch(DELAY_MENTION) as mock_delay:
        r = client.post(
            f"/api/v1/tasks/{world['ids']['task_id']}/comments",
            headers=world["dev"],
            json={"content": "cc @alice, can you take a look?"},
        )

    assert r.status_code == 201
    mock_delay.assert_called_once()
    args = mock_delay.call_args[0]
    assert args[1] == world["ids"]["alice_id"]


def test_mentioning_yourself_does_not_notify_you(client, world):
    with patch(DELAY_MENTION) as mock_delay:
        r = client.post(
            f"/api/v1/tasks/{world['ids']['task_id']}/comments",
            headers=world["dev"],
            json={"content": "note to self @dev"},
        )

    assert r.status_code == 201
    mock_delay.assert_not_called()


def test_mentioning_someone_outside_the_team_does_nothing(client, world):
    with patch(DELAY_MENTION) as mock_delay:
        r = client.post(
            f"/api/v1/tasks/{world['ids']['task_id']}/comments",
            headers=world["dev"],
            json={"content": "cc @outsider"},
        )

    assert r.status_code == 201
    mock_delay.assert_not_called()


def test_mentioning_an_unknown_username_is_not_an_error(client, world):
    r = client.post(
        f"/api/v1/tasks/{world['ids']['task_id']}/comments",
        headers=world["dev"],
        json={"content": "cc @nobody-here"},
    )
    assert r.status_code == 201


def test_a_mentioned_watcher_gets_only_the_mention_notification_not_a_duplicate(client, world):
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])

    alice_headers = {
        "Authorization": "Bearer "
        + client.post("/api/v1/auth/login", json={"username": "alice", "password": "password123"}).json["access_token"]
    }
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=alice_headers)

    with patch(DELAY_COMMENT) as mock_comment_delay, patch(DELAY_MENTION) as mock_mention_delay:
        r = client.post(
            f"/api/v1/tasks/{world['ids']['task_id']}/comments",
            headers=world["dev"],
            json={"content": "cc @alice"},
        )

    assert r.status_code == 201
    mock_comment_delay.assert_not_called()  # alice is a watcher, but was mentioned -- one notification, not two
    mock_mention_delay.assert_called_once()
    assert mock_mention_delay.call_args[0][1] == world["ids"]["alice_id"]
