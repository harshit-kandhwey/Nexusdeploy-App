"""
G6: scoped API keys. A key authenticates a request the way a JWT access token does, but is
long-lived (it expires after a configured time, the holder can revoke it, and its owner's password
change or deactivation ends it) and carries a single scope. "read" (the default) is GET only;
"write" adds creating tasks, comments and time entries and updating tasks, and nothing else. A key
works only on a route that asks for a scope (see utils/decorators.py), so a new route is closed to
keys until someone opens it. Meant for a server-to-server integration (a reporting job, a sync
script), not a person: there is no login flow for a key, only creation by an already-authenticated
user.

The plaintext key is shown exactly once, at creation, and never stored — only its SHA-256
hash. A leaked database backup does not leak usable keys.
"""

import hashlib
import secrets
from datetime import timedelta

from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..models.api_key import ApiKey
from ..models.types import utcnow

KEY_PREFIX = "ndk_"  # identifies a Nexusdeploy key at a glance in logs and secret scanners
LAST_USED_STAMP_SECONDS = 300  # last_used_at is at most this stale; one write per key per 5 minutes


def generate_key():
    """A new plaintext key: KEY_PREFIX + 32 bytes of urlsafe randomness."""
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(plaintext):
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _expiry(key):
    """
    When the key stops working. A key with no expiry was written by an instance from before keys expired; it
    gets the default life counted from its creation, so it does not live forever.
    """
    if key.expires_at is not None:
        return key.expires_at
    return key.created_at + timedelta(days=current_app.config["API_KEY_DEFAULT_DAYS"])


def _usable(key):
    """Not expired, and made since the owner's token_version last moved (a password change or deactivation)."""
    if _expiry(key) <= utcnow():
        return False
    return key.user is not None and key.owner_token_version == key.user.token_version


def find_api_key(plaintext):
    """The usable ApiKey for plaintext or None. A read only: see resolve_api_key, which also stamps the use."""
    if not plaintext or not plaintext.startswith(KEY_PREFIX):
        return None
    key = ApiKey.query.filter_by(key_hash=hash_key(plaintext), revoked_at=None).first()
    return key if key is not None and _usable(key) else None


def resolve_api_key(plaintext):
    """
    The active (not revoked) ApiKey for plaintext, or None if it is missing, malformed, unknown
    or revoked. Touches last_used_at on a hit — best-effort, like every other usage stamp in
    this app, never raises.
    """
    key = find_api_key(plaintext)
    if key is not None and _stamp_is_due(key):
        key.last_used_at = utcnow()
        try:
            db.session.commit()
        except SQLAlchemyError:
            # The stamp is bookkeeping: a failed write must not turn a valid request into a 500.
            db.session.rollback()
            current_app.logger.exception("api key last_used_at stamp failed; request continues")
    return key


def _stamp_is_due(key):
    """A busy integration would otherwise write the same row on every request."""
    return key.last_used_at is None or utcnow() - key.last_used_at >= timedelta(seconds=LAST_USED_STAMP_SECONDS)


def active_key_count(user_id):
    """Keys the user could still authenticate with: the ones resolve_api_key would accept (see _usable)."""
    keys = ApiKey.query.filter(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None)).all()
    return sum(1 for key in keys if _usable(key))
