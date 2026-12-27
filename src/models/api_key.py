from ..extensions import db
from .types import UTCDateTime, utcnow

SCOPES = ("read", "write")
# What each stored scope lets a request ask for. A scope that is not listed here grants nothing.
SCOPE_GRANTS = {"read": ("read",), "write": ("read", "write")}


class ApiKey(db.Model):
    __tablename__ = "api_keys"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    # SHA-256 hex digest of the key; the plaintext is shown once, at creation, and never stored.
    key_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    scope = db.Column(db.String(20), nullable=False, default="read")
    created_at = db.Column(UTCDateTime, default=utcnow)
    last_used_at = db.Column(UTCDateTime, nullable=True)
    revoked_at = db.Column(UTCDateTime, nullable=True)
    # None means no expiry (a key written before the column existed). New keys always have one.
    expires_at = db.Column(UTCDateTime, nullable=True)
    # The owner's token_version when the key was made: a password change or deactivation moves it on and
    # so ends the key, the same event that ends the owner's sessions.
    owner_token_version = db.Column(db.Integer, nullable=False, default=0, server_default="0")

    user = db.relationship("User")

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "scope": self.scope,
            "created_at": self.created_at.isoformat(),
            "last_used_at": self.last_used_at.isoformat() if self.last_used_at else None,
            "revoked_at": self.revoked_at.isoformat() if self.revoked_at else None,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
        }
