from collections import defaultdict
from datetime import timedelta

from flask import current_app

from ..extensions import celery, db
from ..models.attachment import Attachment
from ..models.notification import Notification
from ..models.task import Task
from ..models.types import utcnow
from ..models.user import User
from ..services.notifications import notify


def _digest_key(kind, user_id, now):
    """One digest per user per kind per UTC day: a redelivered beat task is skipped, tomorrow's is not."""
    return f"digest:{kind}:{user_id}:{now.date().isoformat()}"


def _group_by_assignee(tasks):
    by_user = defaultdict(list)
    for task in tasks:
        by_user[task.assignee_id].append(task)
    return by_user


def _on_users_team(user, task):
    """An assignment can outlive a team move; a digest must not list a task the user can no longer see."""
    return user.role == "admin" or user.team_id == task.project.team_id


def _due_soon(now, window_end):
    return (
        db.session.execute(
            db.select(Task).where(
                Task.due_date.isnot(None),
                Task.due_date >= now,
                Task.due_date < window_end,
                Task.status != "done",
                Task.assignee_id.isnot(None),
            )
        )
        .scalars()
        .all()
    )


def _overdue(now):
    return (
        db.session.execute(
            db.select(Task).where(
                Task.due_date.isnot(None),
                Task.due_date < now,
                Task.status != "done",
                Task.assignee_id.isnot(None),
            )
        )
        .scalars()
        .all()
    )


@celery.task(name="tasks.send_due_soon_digest")
def send_due_soon_digest():
    """
    One digest notification per user listing their tasks due within
    DUE_SOON_WINDOW_HOURS. Idempotent in the sense that matters for at-least-once
    delivery (a single run notifies each user once); run again tomorrow, the
    same still-undone task reappears in the next digest, which is the intended
    reminder behaviour, not a duplicate.
    """
    now = utcnow()
    window_end = now + timedelta(hours=current_app.config["DUE_SOON_WINDOW_HOURS"])
    by_user = _group_by_assignee(_due_soon(now, window_end))

    notified = 0
    for user_id, tasks in by_user.items():
        user = db.session.get(User, user_id)
        if not user or not user.is_active:
            continue
        tasks = [t for t in tasks if _on_users_team(user, t)]
        if not tasks:
            continue
        titles = "; ".join(t.title for t in tasks)
        notify(
            user,
            "task_due_soon",
            title=f"{len(tasks)} task(s) due soon",
            body=f"Due within {current_app.config['DUE_SOON_WINDOW_HOURS']}h: {titles}",
            dedup_key=_digest_key("due_soon", user.id, now),
        )
        notified += 1
    return f"Notified {notified} users of due-soon tasks"


@celery.task(name="tasks.flag_overdue_tasks")
def flag_overdue_tasks():
    """One digest notification per user listing their tasks past due_date and not done."""
    now = utcnow()
    by_user = _group_by_assignee(_overdue(now))

    notified = 0
    for user_id, tasks in by_user.items():
        user = db.session.get(User, user_id)
        if not user or not user.is_active:
            continue
        tasks = [t for t in tasks if _on_users_team(user, t)]
        if not tasks:
            continue
        titles = "; ".join(t.title for t in tasks)
        notify(
            user,
            "task_overdue",
            title=f"{len(tasks)} task(s) overdue",
            body=f"Past due: {titles}",
            dedup_key=_digest_key("overdue", user.id, now),
        )
        notified += 1
    return f"Notified {notified} users of overdue tasks"


@celery.task(name="tasks.purge_old_notifications")
def purge_old_notifications():
    """Delete Notification rows older than NOTIFICATION_RETENTION_DAYS, read or not."""
    cutoff = utcnow() - timedelta(days=current_app.config["NOTIFICATION_RETENTION_DAYS"])
    deleted = db.session.execute(db.delete(Notification).where(Notification.created_at < cutoff)).rowcount
    db.session.commit()
    return f"Purged {deleted} notifications older than {current_app.config['NOTIFICATION_RETENTION_DAYS']} days"


@celery.task(name="tasks.retry_pending_deletions")
def retry_pending_deletions():
    """Retry the object removals that failed after their database row was deleted (services/storage_cleanup.py)."""
    from ..services.storage_cleanup import retry_pending

    removed, still_failing, gave_up = retry_pending()
    return f"Pending deletions: removed {removed}, still failing {still_failing}, {gave_up} gave up"


@celery.task(name="tasks.refresh_workload_analytics")
def refresh_workload_analytics():
    """Recompute and cache each team's workload and cycle-time snapshots (G5), so
    GET /analytics/workload and GET /analytics/cycle-time are cache reads, not live aggregate
    queries, under normal load."""
    from ..services.analytics import refresh_all_teams

    count = refresh_all_teams()
    return f"Refreshed workload and cycle-time analytics for {count} teams"


@celery.task(name="tasks.cleanup_stale_attachment_scans")
def cleanup_stale_attachment_scans():
    """
    Re-queue the scan for an attachment still 'pending' after
    ATTACHMENT_SCAN_TIMEOUT_MINUTES — self-heals a scan message lost to a crashed
    or redeployed worker, which acks_late alone does not cover (the message is
    gone, not merely unacknowledged, once the queue itself has been drained).
    """
    from .scan_tasks import scan_attachment

    cutoff = utcnow() - timedelta(minutes=current_app.config["ATTACHMENT_SCAN_TIMEOUT_MINUTES"])
    stale = (
        db.session.execute(
            db.select(Attachment).where(Attachment.scan_status == "pending", Attachment.created_at < cutoff)
        )
        .scalars()
        .all()
    )
    for attachment in stale:
        scan_attachment.delay(attachment.id)
    return f"Re-queued {len(stale)} stale pending scans"
