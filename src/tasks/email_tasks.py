from flask import current_app

from ..extensions import celery, db
from ..models.comment import Comment
from ..models.task import Task
from ..models.user import User
from ..services.notifications import notify


@celery.task(name="tasks.send_task_assignment_email")
def send_task_assignment_email(task_id, user_id):
    """Notify (in-app + email, per preference) when a task is assigned"""
    task = db.session.get(Task, task_id)
    user = db.session.get(User, user_id)

    if not task or not user:
        current_app.logger.warning(f"send_task_assignment_email: task {task_id} or user {user_id} not found")
        return

    # Delivery is at least once (late acks), and the task may run after a later
    # reassignment: notify only the person who is the assignee now.
    if task.assignee_id != user.id:
        current_app.logger.info(f"send_task_assignment_email: task {task_id} is no longer assigned to user {user_id}")
        return

    notify(
        user,
        "task_assigned",
        title=f"You were assigned: {task.title}",
        body=f"You have been assigned to the task '{task.title}'.",
        entity_type="task",
        entity_id=task.id,
    )
    # Log user_id instead of email — PII compliance (GDPR/CCPA)
    return f"Notified user_id={user.id} of assignment to task {task_id}"


@celery.task(name="tasks.send_comment_notification")
def send_comment_notification(comment_id, user_id):
    """Notify (in-app + email, per preference) when someone comments on your task"""
    comment = db.session.get(Comment, comment_id)
    user = db.session.get(User, user_id)

    if not comment or not user:
        current_app.logger.warning(f"send_comment_notification: comment {comment_id} or user {user_id} not found")
        return

    notify(
        user,
        "comment_added",
        title=f"New comment on '{comment.task.title}'",
        body=comment.content,
        entity_type="task",
        entity_id=comment.task_id,
    )
    # Log user_id instead of email — PII compliance (GDPR/CCPA)
    return f"Notified user_id={user.id} of a comment on task {comment.task_id}"


@celery.task(name="tasks.send_daily_digest")
def send_daily_digest():
    """Log daily digest of tasks for all users (no real email provider wired in yet)"""
    users = db.session.execute(db.select(User).filter_by(is_active=True)).scalars().all()

    # One grouped query instead of one COUNT per user (was a textbook N+1).
    pending_counts = dict(
        db.session.execute(
            db.select(Task.assignee_id, db.func.count(Task.id)).where(Task.status != "done").group_by(Task.assignee_id)
        ).all()
    )

    for user in users:
        pending_tasks = pending_counts.get(user.id, 0)
        # Log user_id instead of email — PII compliance (GDPR/CCPA)
        current_app.logger.info(f"[DIGEST-STUB] user_id={user.id}: {pending_tasks} pending tasks")

    return f"Digest logged for {len(users)} users (no email provider configured)"
