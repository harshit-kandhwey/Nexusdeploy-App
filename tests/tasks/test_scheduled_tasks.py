"""
F3: the beat-scheduled tasks. Each is idempotent (a fresh query against current state,
not a delta), so running one twice is safe. The two digests also send at most one
notification per user per day, so a redelivered run is skipped (conftest clears that record
between tests).
"""

from datetime import timedelta
from unittest.mock import patch

import pytest

from src.extensions import db
from src.models.attachment import Attachment
from src.models.notification import Notification
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.types import utcnow
from src.models.user import User
from src.tasks.scheduled_tasks import (
    cleanup_stale_attachment_scans,
    flag_overdue_tasks,
    purge_old_notifications,
    send_due_soon_digest,
)

GET_EMAIL_BACKEND = "src.services.notifications.get_email_backend"


@pytest.fixture
def world(app):
    with app.app_context():
        team = Team(name="T")
        db.session.add(team)
        db.session.commit()
        user = User(email="a@x.com", username="a", full_name="A", team_id=team.id)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        return {"team_id": team.id, "user_id": user.id, "project_id": project.id}


def _task(world, **overrides):
    kwargs = {
        "title": "T",
        "project_id": world["project_id"],
        "creator_id": world["user_id"],
        "assignee_id": world["user_id"],
        "status": "todo",
    }
    kwargs.update(overrides)
    task = Task(**kwargs)
    db.session.add(task)
    db.session.commit()
    return task


# ── send_due_soon_digest ──────────────────────────────────────────────────────


def test_due_soon_digest_notifies_the_assignee_once_for_multiple_tasks(app, world):
    with app.app_context():
        _task(world, title="A", due_date=utcnow() + timedelta(hours=2))
        _task(world, title="B", due_date=utcnow() + timedelta(hours=20))

        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            result = send_due_soon_digest()

        assert "Notified 1 users" in result
        mock_get_backend.return_value.send.assert_called_once()
        assert Notification.query.filter_by(event_type="task_due_soon").count() == 1


def test_due_soon_digest_ignores_a_task_with_no_due_date(app, world):
    with app.app_context():
        _task(world, due_date=None)

        with patch(GET_EMAIL_BACKEND):
            send_due_soon_digest()

        assert Notification.query.filter_by(event_type="task_due_soon").count() == 0


def test_due_soon_digest_ignores_a_done_task(app, world):
    with app.app_context():
        _task(world, due_date=utcnow() + timedelta(hours=2), status="done")

        with patch(GET_EMAIL_BACKEND):
            send_due_soon_digest()

        assert Notification.query.filter_by(event_type="task_due_soon").count() == 0


def test_due_soon_digest_ignores_a_task_outside_the_window(app, world):
    with app.app_context():
        _task(world, due_date=utcnow() + timedelta(days=10))

        with patch(GET_EMAIL_BACKEND):
            send_due_soon_digest()

        assert Notification.query.filter_by(event_type="task_due_soon").count() == 0


def test_due_soon_digest_ignores_an_already_overdue_task(app, world):
    """The window is [now, now+window), so a task that's already overdue belongs
    to flag_overdue_tasks, not this digest — plant-confirmed: a >= due_date bound
    with no lower limit would double-notify."""
    with app.app_context():
        _task(world, due_date=utcnow() - timedelta(hours=1))

        with patch(GET_EMAIL_BACKEND):
            send_due_soon_digest()

        assert Notification.query.filter_by(event_type="task_due_soon").count() == 0


def test_due_soon_digest_ignores_an_unassigned_task(app, world):
    with app.app_context():
        _task(world, due_date=utcnow() + timedelta(hours=2), assignee_id=None)

        with patch(GET_EMAIL_BACKEND):
            send_due_soon_digest()

        assert Notification.query.filter_by(event_type="task_due_soon").count() == 0


def test_due_soon_digest_skips_an_inactive_assignee(app, world):
    with app.app_context():
        user = db.session.get(User, world["user_id"])
        user.is_active = False
        db.session.commit()
        _task(world, due_date=utcnow() + timedelta(hours=2))

        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            send_due_soon_digest()

        mock_get_backend.return_value.send.assert_not_called()


# ── flag_overdue_tasks ────────────────────────────────────────────────────────


def test_flag_overdue_notifies_the_assignee(app, world):
    with app.app_context():
        _task(world, due_date=utcnow() - timedelta(hours=1))

        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            result = flag_overdue_tasks()

        assert "Notified 1 users" in result
        mock_get_backend.return_value.send.assert_called_once()
        assert Notification.query.filter_by(event_type="task_overdue").count() == 1


def test_flag_overdue_ignores_a_task_due_in_the_future(app, world):
    with app.app_context():
        _task(world, due_date=utcnow() + timedelta(hours=1))

        with patch(GET_EMAIL_BACKEND):
            flag_overdue_tasks()

        assert Notification.query.filter_by(event_type="task_overdue").count() == 0


def test_flag_overdue_ignores_a_done_task(app, world):
    with app.app_context():
        _task(world, due_date=utcnow() - timedelta(hours=1), status="done")

        with patch(GET_EMAIL_BACKEND):
            flag_overdue_tasks()

        assert Notification.query.filter_by(event_type="task_overdue").count() == 0


def test_flag_overdue_respects_the_overdue_preference(app, world):
    with app.app_context():
        user = db.session.get(User, world["user_id"])
        user.notify_email_on_overdue = False
        db.session.commit()
        _task(world, due_date=utcnow() - timedelta(hours=1))

        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            flag_overdue_tasks()

        mock_get_backend.return_value.send.assert_not_called()
        # In-app row is still written even with email opted out.
        assert Notification.query.filter_by(event_type="task_overdue").count() == 1


# ── purge_old_notifications ───────────────────────────────────────────────────


def test_purge_removes_notifications_past_the_retention_window(app, world):
    with app.app_context():
        old = Notification(user_id=world["user_id"], event_type="task_assigned", title="old", body="")
        db.session.add(old)
        db.session.commit()
        old.created_at = utcnow() - timedelta(days=200)
        db.session.commit()

        result = purge_old_notifications()

        assert "Purged 1" in result
        assert Notification.query.count() == 0


def test_purge_keeps_notifications_inside_the_retention_window(app, world):
    with app.app_context():
        recent = Notification(user_id=world["user_id"], event_type="task_assigned", title="recent", body="")
        db.session.add(recent)
        db.session.commit()

        purge_old_notifications()

        assert Notification.query.count() == 1


def test_purge_removes_a_read_notification_too(app, world):
    """Retention applies regardless of read state -- read is not a shortcut to
    'safe to delete now', old is."""
    with app.app_context():
        old = Notification(user_id=world["user_id"], event_type="task_assigned", title="old", body="", read_at=utcnow())
        db.session.add(old)
        db.session.commit()
        old.created_at = utcnow() - timedelta(days=200)
        db.session.commit()

        purge_old_notifications()

        assert Notification.query.count() == 0


# ── cleanup_stale_attachment_scans ────────────────────────────────────────────


def _attachment(world, **overrides):
    kwargs = {
        "filename": "f.pdf",
        "storage_key": "attachments/x/f.pdf",
        "task_id": _task(world).id,
        "uploaded_by": world["user_id"],
        "scan_status": "pending",
    }
    kwargs.update(overrides)
    a = Attachment(**kwargs)
    db.session.add(a)
    db.session.commit()
    return a


def test_cleanup_requeues_a_stale_pending_scan(app, world):
    with app.app_context():
        a = _attachment(world)
        a.created_at = utcnow() - timedelta(hours=2)
        db.session.commit()

        with patch("src.tasks.scan_tasks.scan_attachment.delay") as mock_delay:
            result = cleanup_stale_attachment_scans()

        assert "Re-queued 1" in result
        mock_delay.assert_called_once_with(a.id)


def test_cleanup_leaves_a_fresh_pending_scan_alone(app, world):
    with app.app_context():
        _attachment(world)  # created_at defaults to now

        with patch("src.tasks.scan_tasks.scan_attachment.delay") as mock_delay:
            cleanup_stale_attachment_scans()

        mock_delay.assert_not_called()


def test_cleanup_leaves_a_clean_attachment_alone(app, world):
    with app.app_context():
        a = _attachment(world, scan_status="clean")
        a.created_at = utcnow() - timedelta(hours=2)
        db.session.commit()

        with patch("src.tasks.scan_tasks.scan_attachment.delay") as mock_delay:
            cleanup_stale_attachment_scans()

        mock_delay.assert_not_called()


# ── a digest is sent once per user per day ──────────────────────────────────────


def test_a_redelivered_due_soon_digest_is_not_sent_twice(app, world):
    with app.app_context():
        _task(world, title="A", due_date=utcnow() + timedelta(hours=2))

        with patch(GET_EMAIL_BACKEND) as mock_get_backend:
            send_due_soon_digest()
            send_due_soon_digest()  # the broker redelivered the beat task

        assert Notification.query.filter_by(event_type="task_due_soon").count() == 1
        mock_get_backend.return_value.send.assert_called_once()


def test_a_redelivered_overdue_digest_is_not_sent_twice(app, world):
    with app.app_context():
        _task(world, title="A", due_date=utcnow() - timedelta(hours=2))

        with patch(GET_EMAIL_BACKEND):
            flag_overdue_tasks()
            flag_overdue_tasks()

        assert Notification.query.filter_by(event_type="task_overdue").count() == 1


def test_the_digest_is_sent_again_the_next_day(app, world):
    from datetime import datetime, timezone

    with app.app_context():
        _task(world, title="A", due_date=utcnow() - timedelta(hours=2))
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)

        from src import extensions

        try:
            with patch(GET_EMAIL_BACKEND):
                flag_overdue_tasks()
                with patch("src.tasks.scheduled_tasks.utcnow", return_value=tomorrow):
                    flag_overdue_tasks()  # tomorrow's run: a new key, so it is a new reminder

            assert Notification.query.filter_by(event_type="task_overdue").count() == 2
        finally:
            key = f"notify_dedup:digest:overdue:{world['user_id']}:{tomorrow.date().isoformat()}"
            extensions.redis_client.delete(key)
