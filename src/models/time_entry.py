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

    def to_dict(self):
        return {
            "id": self.id,
            "task_id": self.task_id,
            "user": self.user.to_dict() if self.user else None,
            "minutes": self.minutes,
            "note": self.note,
            "created_at": self.created_at.isoformat(),
        }
