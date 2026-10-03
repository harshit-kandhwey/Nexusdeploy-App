"""
G6: scoped API keys. A key authenticates a request the way a JWT access token does, but is
long-lived (no expiry, revoked by the holder) and carries a single scope — today, only "read"
(GET only). Meant for a server-to-server integration (a reporting job, a sync script), not a
person: there is no login flow for a key, only creation by an already-authenticated user.

The plaintext key is shown exactly once, at creation, and never stored — only its SHA-256
hash. A leaked database backup does not leak usable keys.
"""

import hashlib
import secrets

from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..models.api_key import ApiKey
from ..models.types import utcnow

KEY_PREFIX = "ndk_"  # identifies a Nexusdeploy key at a glance in logs and secret scanners


def generate_key():
    """A new plaintext key: KEY_PREFIX + 32 bytes of urlsafe randomness."""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(plaintext):
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def resolve_api_key(plaintext):
    """
    The active (not revoked) ApiKey for plaintext, or None if it is missing, malformed, unknown
    or revoked. Touches last_used_at on a hit — best-effort, like every other usage stamp in
    this app, never raises.
    """
    if not plaintext or not plaintext.startswith(KEY_PREFIX):
        return None
    key = ApiKey.query.filter_by(key_hash=hash_key(plaintext), revoked_at=None).first()
    if key is not None:
        key.last_used_at = utcnow()
        try:
            db.session.commit()
        except SQLAlchemyError:
            # The stamp is bookkeeping: a failed write must not turn a valid request into a 500.
            db.session.rollback()
            current_app.logger.exception("api key last_used_at stamp failed; request continues")
    return key
