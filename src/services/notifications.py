from flask import current_app
from redis.exceptions import RedisError

from .. import extensions
from ..adapters.email import EmailError, get_email_backend
from ..extensions import db
from ..models.notification import Notification

# A redelivered Celery task reuses its request id, so the key outlives any realistic redelivery window.
DEDUP_TTL_SECONDS = 7 * 24 * 3600

# event_type -> the User column that gates its email. The in-app row (below) is
# always written regardless of this; there is currently no in-app opt-out.
_EMAIL_PREFERENCE_COLUMN = {
    "task_assigned": "notify_email_on_assignment",
    "comment_added": "notify_email_on_comment",
    "task_due_soon": "notify_email_on_due_soon",
    "task_overdue": "notify_email_on_overdue",
    "mention": "notify_email_on_mention",
}


def _claim(dedup_key):
    """True if this is the first claim on dedup_key. Fails open on a Redis outage (a duplicate
    is then possible, which is no worse than having no dedup at all)."""
    client = extensions.redis_client
    if dedup_key is None or client is None:
        return True
    try:
        return bool(client.set(f"notify_dedup:{dedup_key}", 1, nx=True, ex=DEDUP_TTL_SECONDS))
    except RedisError:
        current_app.logger.exception("notify: dedup check unavailable, delivering without dedup")
        return True


def _release(dedup_key):
    client = extensions.redis_client
    if dedup_key is None or client is None:
        return
    try:
        client.delete(f"notify_dedup:{dedup_key}")
    except RedisError:
        current_app.logger.exception("notify: could not release dedup key after a failed write")


def notify(user, event_type, title, body, entity_type=None, entity_id=None, dedup_key=None):
    """
    Record an in-app notification for user and, unless they have opted out via
    the matching notify_email_on_* preference, email them too. Best-effort on
    the email: a send failure is logged, never raised, since the caller's own
    mutation (the assignment, the comment) already committed and must not be
    undone by a mail server being down.

    Delivery is at least once (Celery late acks), so a caller passes a dedup_key that is
    stable across a redelivery (its task request id). A repeat of an already-claimed key
    is a no-op. The claim is released if the in-app write fails, so a retry can still deliver.
    """
    if not _claim(dedup_key):
        current_app.logger.info("notify: duplicate delivery skipped (dedup_key=%s)", dedup_key)
        return

    db.session.add(
        Notification(
            user_id=user.id,
            event_type=event_type,
            title=title,
            body=body,
            entity_type=entity_type,
            entity_id=entity_id,
        )
    )
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        _release(dedup_key)
        raise

    preference_column = _EMAIL_PREFERENCE_COLUMN.get(event_type)
    if preference_column is not None and not getattr(user, preference_column):
        return

    try:
        get_email_backend().send(user.email, title, body)
    except EmailError:
        current_app.logger.exception("notify: email send failed for user_id=%s event_type=%s", user.id, event_type)
