from flask import current_app

from ..adapters.email import EmailError, get_email_backend
from ..extensions import celery, db
from ..models.comment import Comment
from ..models.task import Task
from ..models.user import User
from ..services.account_tokens import (
    link_for,
    make_email_verification_token,
    make_password_reset_token,
    make_registration_token,
)
from ..services.notifications import notify


def _dedup_key(task):
    # The request id is the same on a redelivery of the same message, and differs per enqueue.
    # None when called directly (no broker request), which skips dedup.
    return getattr(task.request, "id", None)


def _may_be_told_about(user, task):
    """An active user who is an admin or on the task's team. A watcher or assignee who has since left the
    team (or was deactivated) must not receive the task's title or a comment's text."""
    if not user.is_active:
        return False
    return user.role == "admin" or user.team_id == task.project.team_id


@celery.task(name="tasks.send_task_assignment_email", bind=True)
def send_task_assignment_email(self, task_id, user_id):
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

    if not _may_be_told_about(user, task):
        current_app.logger.info(f"send_task_assignment_email: user {user_id} may not see task {task_id}")
        return

    notify(
        user,
        "task_assigned",
        title=f"You were assigned: {task.title}",
        body=f"You have been assigned to the task '{task.title}'.",
        entity_type="task",
        entity_id=task.id,
        dedup_key=_dedup_key(self),
    )
    # Log user_id instead of email — PII compliance (GDPR/CCPA)
    return f"Notified user_id={user.id} of assignment to task {task_id}"


@celery.task(name="tasks.send_comment_notification", bind=True)
def send_comment_notification(self, comment_id, user_id):
    """Notify (in-app + email, per preference) when someone comments on your task"""
    comment = db.session.get(Comment, comment_id)
    user = db.session.get(User, user_id)

    if not comment or not user:
        current_app.logger.warning(f"send_comment_notification: comment {comment_id} or user {user_id} not found")
        return

    if not _may_be_told_about(user, comment.task):
        current_app.logger.info(f"send_comment_notification: user {user_id} may not see task {comment.task_id}")
        return

    notify(
        user,
        "comment_added",
        title=f"New comment on '{comment.task.title}'",
        body=comment.content,
        entity_type="task",
        entity_id=comment.task_id,
        dedup_key=_dedup_key(self),
    )
    # Log user_id instead of email — PII compliance (GDPR/CCPA)
    return f"Notified user_id={user.id} of a comment on task {comment.task_id}"


@celery.task(name="tasks.send_mention_notification", bind=True)
def send_mention_notification(self, comment_id, user_id):
    """Notify (in-app + email, per preference) when someone @mentions you in a comment"""
    comment = db.session.get(Comment, comment_id)
    user = db.session.get(User, user_id)

    if not comment or not user:
        current_app.logger.warning(f"send_mention_notification: comment {comment_id} or user {user_id} not found")
        return

    if not _may_be_told_about(user, comment.task):
        current_app.logger.info(f"send_mention_notification: user {user_id} may not see task {comment.task_id}")
        return

    notify(
        user,
        "mention",
        title=f"You were mentioned on '{comment.task.title}'",
        body=comment.content,
        entity_type="task",
        entity_id=comment.task_id,
        dedup_key=_dedup_key(self),
    )
    # Log user_id instead of email — PII compliance (GDPR/CCPA)
    return f"Notified user_id={user.id} of a mention on task {comment.task_id}"


# The two account emails build their token here, not in the caller: a task's arguments sit in the
# broker, and a token in the broker would be a credential at rest in Redis.
def _send_account_email(user, subject, intro, link_setting, token, ttl_setting):
    link = link_for(link_setting, token)
    ttl_minutes = current_app.config[ttl_setting] // 60
    lines = [intro, ""]
    lines.append(link if link else f"Your token: {token}")
    lines += ["", f"This is valid for {ttl_minutes} minutes. If you did not ask for it, ignore this email."]
    try:
        get_email_backend().send(user.email, subject, "\n".join(lines))
    except EmailError:
        current_app.logger.exception("account email send failed for user_id=%s", user.id)


@celery.task(name="tasks.send_password_reset_email")
def send_password_reset_email(user_id):
    """Email a password-reset token to an active user. User id 0 is the "no account" placeholder: nothing is sent."""
    if user_id == 0:
        return
    user = db.session.get(User, user_id)
    if not user or not user.is_active:
        current_app.logger.warning(f"send_password_reset_email: user {user_id} not found or inactive")
        return
    _send_account_email(
        user,
        "Reset your password",
        "Use this to choose a new password:",
        "PASSWORD_RESET_URL",
        make_password_reset_token(user),
        "PASSWORD_RESET_TTL_SECONDS",
    )
    return f"Sent password reset to user_id={user.id}"


@celery.task(name="tasks.send_registration_email")
def send_registration_email(email, username, full_name):
    """
    Answer a registration request by email. Registering stores nothing and always gets the same reply, so
    whether the address or the name is already in use is told only to the owner of the address, here:

      address already has an account   a note saying so, pointing at the password reset
      user name already in use         a note asking for another name
      otherwise                        the link that creates the account (with its password) when it is used

    The token is built here, not by the caller: a task's arguments sit in the broker, and a token there would
    be a credential at rest in Redis.
    """
    if User.query.filter(db.func.lower(User.email) == email).first():
        subject = "You already have an account"
        lines = [
            "Someone used this address to register, but it already has an account.",
            "If that was you and you forgot your password, ask for a password reset instead.",
            "If it was not you, ignore this email.",
        ]
    elif User.query.filter(db.func.lower(User.username) == username).first():
        subject = "That user name is not available"
        lines = [
            f'The user name "{username}" is already taken, so no account was created.',
            "Register again with another user name.",
        ]
    else:
        token = make_registration_token(email, username, full_name)
        link = link_for("REGISTRATION_URL", token)
        ttl_hours = current_app.config["EMAIL_VERIFICATION_TTL_SECONDS"] // 3600
        subject = "Finish creating your account"
        lines = [
            "Use this to choose a password and create your account:",
            "",
            f"User name: {username}",
            f"Display name: {full_name or '(none)'}",
            "If this is not the name you chose, do not use this link.",
            "",
        ]
        lines.append(link if link else f"Your token: {token}")
        lines += ["", f"This is valid for {ttl_hours} hours. If you did not ask for it, ignore this email."]
    try:
        get_email_backend().send(email, subject, "\n".join(lines))
    except EmailError:
        current_app.logger.exception("registration email send failed")
    return "Answered a registration request"


@celery.task(name="tasks.send_verification_email")
def send_verification_email(user_id):
    """Email an address-verification token, unless the address is already verified"""
    user = db.session.get(User, user_id)
    if not user or not user.is_active or user.email_verified_at is not None:
        current_app.logger.info(f"send_verification_email: nothing to send for user {user_id}")
        return
    _send_account_email(
        user,
        "Verify your email address",
        "Confirm this address belongs to you:",
        "EMAIL_VERIFICATION_URL",
        make_email_verification_token(user),
        "EMAIL_VERIFICATION_TTL_SECONDS",
    )
    return f"Sent verification to user_id={user.id}"
