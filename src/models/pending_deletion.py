from ..extensions import db
from .types import UTCDateTime, utcnow


class PendingDeletion(db.Model):
    """
    A stored object whose database row is already gone but whose removal from object storage failed. beat's
    tasks.retry_pending_deletions tries again until it succeeds or gives up (services/storage_cleanup.py).
    Only the key, a short reason and the error's class are kept, never a storage message (it can name hosts).
    """

    __tablename__ = "pending_deletions"

    id = db.Column(db.Integer, primary_key=True)
    storage_key = db.Column(db.String(500), nullable=False, unique=True)
    reason = db.Column(db.String(100), nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    last_error = db.Column(db.String(100))
    created_at = db.Column(UTCDateTime, nullable=False, default=utcnow)
    next_attempt_at = db.Column(UTCDateTime, nullable=False, default=utcnow, index=True)
