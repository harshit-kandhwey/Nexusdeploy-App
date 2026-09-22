from ..extensions import db
from .types import UTCDateTime, utcnow


class Notification(db.Model):
    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    # task_assigned, comment_added, ... see NOTIFICATION_EVENT_TYPES.
    event_type = db.Column(db.String(50), nullable=False)
    title = db.Column(db.String(255), nullable=False)
    body = db.Column(db.Text)
    entity_type = db.Column(db.String(50))
    entity_id = db.Column(db.Integer)
    read_at = db.Column(UTCDateTime)
    created_at = db.Column(UTCDateTime, default=utcnow)

    user = db.relationship("User")

    # The list route always filters by user and sorts by recency; one index serves both.
    __table_args__ = (db.Index("ix_notifications_user_id_created_at", "user_id", "created_at"),)

    def to_dict(self):
        return {
            "id": self.id,
            "event_type": self.event_type,
            "title": self.title,
            "body": self.body,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "read": self.read_at is not None,
            "created_at": self.created_at.isoformat(),
        }
