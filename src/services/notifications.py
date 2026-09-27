from flask import current_app

from ..adapters.email import EmailError, get_email_backend
from ..extensions import db
from ..models.notification import Notification

# event_type -> the User column that gates its email. The in-app row (below) is
# always written regardless of this; there is currently no in-app opt-out.
_EMAIL_PREFERENCE_COLUMN = {
    "task_assigned": "notify_email_on_assignment",
    "comment_added": "notify_email_on_comment",
    "task_due_soon": "notify_email_on_due_soon",
    "task_overdue": "notify_email_on_overdue",
    "mention": "notify_email_on_mention",
}


def notify(user, event_type, title, body, entity_type=None, entity_id=None):
    """
    Record an in-app notification for user and, unless they have opted out via
    the matching notify_email_on_* preference, email them too. Best-effort on
    the email: a send failure is logged, never raised, since the caller's own
    mutation (the assignment, the comment) already committed and must not be
    undone by a mail server being down.
    """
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
    db.session.commit()

    preference_column = _EMAIL_PREFERENCE_COLUMN.get(event_type)
    if preference_column is not None and not getattr(user, preference_column):
        return

    try:
        get_email_backend().send(user.email, title, body)
    except EmailError:
        current_app.logger.exception("notify: email send failed for user_id=%s event_type=%s", user.id, event_type)
