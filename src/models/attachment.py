from ..extensions import db
from ..utils.validation import SCAN_STATUSES
from .types import UTCDateTime, utcnow


class Attachment(db.Model):
    __tablename__ = "attachments"

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    file_size = db.Column(db.Integer)  # in bytes
    mime_type = db.Column(db.String(100))
    storage_key = db.Column(db.String(500), nullable=False)  # key in the storage backend
    task_id = db.Column(db.Integer, db.ForeignKey("tasks.id"), nullable=False)
    uploaded_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    created_at = db.Column(UTCDateTime, default=utcnow)
    # "pending" until the scan task runs; only "clean" is downloadable. See SCAN_STATUSES.
    scan_status = db.Column(db.String(20), nullable=False, default=SCAN_STATUSES[0])

    # Relationships
    task = db.relationship("Task", back_populates="attachments")
    uploader = db.relationship("User")

    def to_dict(self):
        return {
            "id": self.id,
            "filename": self.filename,
            "file_size": self.file_size,
            "mime_type": self.mime_type,
            "task_id": self.task_id,
            "uploaded_by": self.uploader.username if self.uploader else None,
            "created_at": self.created_at.isoformat(),
            "scan_status": self.scan_status,
        }
