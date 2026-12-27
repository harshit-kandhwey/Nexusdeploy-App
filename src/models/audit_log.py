from sqlalchemy import event
from sqlalchemy.orm import validates

from ..extensions import db
from ..runtime.api_key_context import current_api_key_id
from ..runtime.logs import current_trace_id
from ..runtime.request_id import current_request_id
from .types import UTCDateTime, utcnow

# What a time-entry row holds in place of a note that erasure removed (or that was written after it).
NOTE_REMOVED = {"removed": True}


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    # created, updated, deleted
    action = db.Column(db.String(50), nullable=False)
    # task, project, user, etc.
    entity_type = db.Column(db.String(50), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    changes = db.Column(db.JSON)  # Store what changed
    # Correlates the row with the request's logs and response header (X-Request-ID).
    request_id = db.Column(db.String(64), default=current_request_id)
    # The OpenTelemetry trace the request ran in, when tracing is on; joins the row to the trace backend.
    trace_id = db.Column(db.String(32), default=current_trace_id)
    ip_address = db.Column(db.String(45))
    user_agent = db.Column(db.String(255))
    created_at = db.Column(UTCDateTime, default=utcnow, index=True)

    user = db.relationship("User")

    @validates("user_agent")
    def _fit_user_agent(self, _key, value):
        """The client chooses this header, and PostgreSQL refuses a value longer than the column (a 500 at
        commit that would also lose the audit row of a failed login). Every writer goes through here."""
        return value[:255] if isinstance(value, str) else value

    def to_dict(self):
        return {
            "id": self.id,
            "user": self.user.username if self.user else "system",
            "action": self.action,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "changes": self.changes,
            "created_at": self.created_at.isoformat(),
        }


@event.listens_for(AuditLog, "before_insert")
def _name_the_api_key(_mapper, _connection, row):
    """A change made with an API key says which one, whatever wrote the row: changes["api_key_id"], no column."""
    key_id = current_api_key_id()
    if key_id is not None:
        row.changes = {**(row.changes or {}), "api_key_id": key_id}
