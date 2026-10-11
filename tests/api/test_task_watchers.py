"""G4: task watchers — watch/unwatch a task, list its watchers, and get notified of its comments."""

from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User

DELAY_COMMENT = "src.tasks.email_tasks.send_comment_notification.delay"


@pytest.fixture
def world(app, client):
    with app.app_context():
        team = Team(name="Alpha")
        db.session.add(team)
        db.session.commit()

        dev = User(email="dev@x.com", username="dev", full_name="Dev", role="developer", team_id=team.id)
        dev.set_password("password123")
        other = User(email="other@x.com", username="other", full_name="Other", role="developer", team_id=team.id)
        other.set_password("password123")
        db.session.add_all([dev, other])
        db.session.commit()

        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="T", project_id=project.id, creator_id=dev.id)
        db.session.add(task)
        db.session.commit()

        ids = {"task_id": task.id, "other_id": other.id}

    def login(username):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": "password123"})
        return {"Authorization": f"Bearer {r.json['access_token']}"}

    return {"dev": login("dev"), "other": login("other"), "ids": ids}


def test_no_watchers_at_first(client, world):
    r = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/watchers", headers=world["dev"])
    assert r.status_code == 200 and r.json["watchers"] == []


def test_watching_adds_the_caller(client, world):
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])
    assert r.status_code == 200 and r.json == {"watching": True, "watcher_count": 1}

    listed = client.get(f"/api/v1/tasks/{world['ids']['task_id']}/watchers", headers=world["dev"])
    assert [w["username"] for w in listed.json["watchers"]] == ["dev"]


def test_watching_twice_is_idempotent(client, world):
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])
    r = client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])
    assert r.status_code == 200 and r.json["watcher_count"] == 1


def test_unwatching_removes_the_caller(client, world):
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])
    r = client.delete(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])
    assert r.status_code == 200 and r.json == {"watching": False, "watcher_count": 0}


def test_unwatching_when_not_watching_is_idempotent(client, world):
    r = client.delete(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])
    assert r.status_code == 200 and r.json["watcher_count"] == 0


def test_a_comment_notifies_a_watcher_who_is_not_the_author(client, world):
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["other"])

    with patch(DELAY_COMMENT) as mock_delay:
        r = client.post(
            f"/api/v1/tasks/{world['ids']['task_id']}/comments", headers=world["dev"], json={"content": "hi"}
        )

    assert r.status_code == 201
    mock_delay.assert_called_once()
    args = mock_delay.call_args[0]
    assert args[1] == world["ids"]["other_id"]


def test_a_comments_own_author_is_never_notified_even_if_watching(client, world):
    client.post(f"/api/v1/tasks/{world['ids']['task_id']}/watch", headers=world["dev"])

    with patch(DELAY_COMMENT) as mock_delay:
        r = client.post(
            f"/api/v1/tasks/{world['ids']['task_id']}/comments", headers=world["dev"], json={"content": "hi"}
        )

    assert r.status_code == 201
    mock_delay.assert_not_called()


def _lose_the_race(task_id, user_id, competitor_inserts=True, delete_task=False):
    """A commit that fails the way a lost race does: after the competing request's own change went in."""
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    real_commit = db.session.commit

    def commit():
        db.session.rollback()  # this request's own insert is discarded, as a failed commit discards it
        if competitor_inserts:
            db.session.execute(
                text("INSERT INTO task_watchers (task_id, user_id) VALUES (:t, :u)"), {"t": task_id, "u": user_id}
            )
        if delete_task:
            db.session.execute(text("DELETE FROM task_watchers WHERE task_id = :t"), {"t": task_id})
            db.session.execute(text("DELETE FROM tasks WHERE id = :t"), {"t": task_id})
        real_commit()
        raise IntegrityError("INSERT", {}, Exception("unique"))

    return commit


def _dev_id(app):
    with app.app_context():
        return User.query.filter_by(username="dev").first().id


def test_a_concurrent_duplicate_watch_is_success_and_the_watch_exists(app, client, world):
    task_id = world["ids"]["task_id"]
    with patch.object(db.session, "commit", _lose_the_race(task_id, _dev_id(app))):
        r = client.post(f"/api/v1/tasks/{task_id}/watch", headers=world["dev"])

    assert r.status_code == 200 and r.json == {"watching": True, "watcher_count": 1}
    listed = client.get(f"/api/v1/tasks/{task_id}/watchers", headers=world["dev"])
    assert [w["username"] for w in listed.json["watchers"]] == ["dev"]


def test_a_failed_insert_that_left_no_watch_is_not_reported_as_watching(app, client, world):
    """CodeRabbit 25: the old answer was 'watching: true' for any IntegrityError, whatever its cause."""
    task_id = world["ids"]["task_id"]
    with patch.object(db.session, "commit", _lose_the_race(task_id, _dev_id(app), competitor_inserts=False)):
        r = client.post(f"/api/v1/tasks/{task_id}/watch", headers=world["dev"])

    assert r.status_code == 409 and "watching" not in r.json
    assert client.get(f"/api/v1/tasks/{task_id}/watchers", headers=world["dev"]).json["watchers"] == []


def test_a_task_deleted_while_the_watch_was_recorded_is_404(app, client, world):
    task_id = world["ids"]["task_id"]
    with patch.object(
        db.session, "commit", _lose_the_race(task_id, _dev_id(app), competitor_inserts=False, delete_task=True)
    ):
        r = client.post(f"/api/v1/tasks/{task_id}/watch", headers=world["dev"])

    assert r.status_code == 404
