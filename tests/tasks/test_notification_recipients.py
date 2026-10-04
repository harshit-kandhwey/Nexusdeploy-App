"""Who may be notified about a task: an active user who is an admin or on the task's team. A watcher or
assignee who left the team, or was deactivated, gets neither the in-app row nor the email."""

from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.comment import Comment
from src.models.notification import Notification
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.services.notifications import notify
from src.tasks.email_tasks import send_comment_notification, send_mention_notification, send_task_assignment_email

GET_EMAIL_BACKEND = "src.services.notifications.get_email_backend"


def _user(username, team, role="developer", is_active=True):
    user = User(
        email=f"{username}@x.com",
        username=username,
        full_name=username,
        role=role,
        team_id=team.id if team else None,
        is_active=is_active,
    )
    user.set_password("password123")
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def world(app):
    with app.app_context():
        team = Team(name="A")
        other = Team(name="B")
        db.session.add_all([team, other])
        db.session.commit()
        author = _user("author", team)
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        task = Task(title="Secret roadmap", project_id=project.id, creator_id=author.id)
        db.session.add(task)
        db.session.commit()
        comment = Comment(content="private budget figures", task_id=task.id, author_id=author.id)
        db.session.add(comment)
        db.session.commit()
        yield {"team": team, "other": other, "task": task, "comment": comment}


def _run(task_fn, comment_or_task_id, user):
    with patch(GET_EMAIL_BACKEND) as backend:
        task_fn(comment_or_task_id, user.id)
    return backend.return_value.send.call_count, Notification.query.filter_by(user_id=user.id).count()


@pytest.mark.parametrize("task_fn", [send_comment_notification, send_mention_notification])
def test_a_user_on_another_team_gets_nothing_about_the_comment(app, world, task_fn):
    with app.app_context():
        outsider = _user("outsider", world["other"])
        sent, rows = _run(task_fn, world["comment"].id, outsider)
    assert (sent, rows) == (0, 0)


@pytest.mark.parametrize("task_fn", [send_comment_notification, send_mention_notification])
def test_an_inactive_user_gets_nothing_about_the_comment(app, world, task_fn):
    with app.app_context():
        gone = _user("gone", world["team"], is_active=False)
        sent, rows = _run(task_fn, world["comment"].id, gone)
    assert (sent, rows) == (0, 0)


@pytest.mark.parametrize("task_fn", [send_comment_notification, send_mention_notification])
def test_a_teammate_and_an_admin_are_still_notified(app, world, task_fn):
    with app.app_context():
        mate = _user("mate", world["team"])
        admin = _user("boss", world["other"], role="admin")
        assert _run(task_fn, world["comment"].id, mate) == (1, 1)
        assert _run(task_fn, world["comment"].id, admin) == (1, 1)


def test_an_assignee_on_another_team_gets_nothing(app, world):
    with app.app_context():
        outsider = _user("outsider", world["other"])
        world["task"].assignee_id = outsider.id
        db.session.commit()
        sent, rows = _run(send_task_assignment_email, world["task"].id, outsider)
    assert (sent, rows) == (0, 0)


def test_notify_itself_skips_an_inactive_user(app, world):
    with app.app_context():
        gone = _user("gone", world["team"], is_active=False)
        with patch(GET_EMAIL_BACKEND) as backend:
            notify(gone, "comment_added", title="t", body="b")
        assert backend.return_value.send.call_count == 0
        assert Notification.query.filter_by(user_id=gone.id).count() == 0
