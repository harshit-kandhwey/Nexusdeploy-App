from ..extensions import db
from .types import UTCDateTime, utcnow


class TimeEntry(db.Model):
    __tablename__ = "time_entries"

    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    minutes = db.Column(db.Integer, nullable=False)
    note = db.Column(db.String(500))
    created_at = db.Column(UTCDateTime, default=utcnow)

    # Relationships
    task = db.relationship("Task", back_populates="time_entries")
    user = db.relationship("User")

    # The API's own rule (1 minute to one day), enforced below the application too: migration d8a1f3c5b7e2.
    __table_args__ = (db.CheckConstraint("minutes BETWEEN 1 AND 1440", name="ck_time_entries_minutes"),)

    def to_dict(self):
        return {
            "id": self.id,
            "task_id": self.task_id,
            "user": self.user.to_public_dict() if self.user else None,
            "minutes": self.minutes,
            "note": self.note,
            "created_at": self.created_at.isoformat(),
        }
