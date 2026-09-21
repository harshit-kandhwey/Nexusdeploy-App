"""
Refresh-token rotation and reuse detection.

Every login starts a *family* of tokens (the `fid` claim). Each use of a refresh token
consumes it and issues a new one in the same family. A refresh token that is presented
again after it was consumed means two parties hold it (the user and a thief, in either
order), and there is no telling which is which, so the whole family is revoked and the
user logs in again.

State lives in Redis, next to the JWT blocklist, and expires with the tokens it describes:
    refresh_used:<jti>       "<unix time consumed>:<fid>"   set once (SET NX), when the token is consumed
    family_revoked:<fid>     "1"                            every token with this fid is refused
"""

import math
import time
import uuid

from .. import extensions


def _redis():
    # Looked up on every call: the client is created when the app is built.
    return extensions.redis_client


def new_family_id():
    return uuid.uuid4().hex


def _ttl(payload):
    return max(math.ceil(payload["exp"] - time.time()), 1)


def is_family_revoked(fid):
    return bool(fid) and bool(_redis().exists(f"family_revoked:{fid}"))


def revoke_family(fid, ttl_seconds):
    """Refuse every token of this family. True only for the call that revoked it."""
    return bool(_redis().set(f"family_revoked:{fid}", "1", nx=True, ex=max(int(ttl_seconds), 1)))


def claim_refresh(payload, fid):
    """
    Consume a refresh token. True for exactly one caller, even under concurrent requests;
    the losers presented an already-consumed token.
    """
    return bool(_redis().set(f"refresh_used:{payload['jti']}", f"{time.time()}:{fid}", nx=True, ex=_ttl(payload)))


def handle_reuse(payload, grace_seconds):
    """
    A refresh token that was consumed (or lost the race to be) is presented again.

    Within `grace_seconds` of consumption it is treated as a client retry or a double
    click: refused, nothing more. After that it is reuse, and the family is revoked.
    A refresh token that was revoked for another reason (logout) was never consumed and
    is not reuse. Returns (family_id, newly_revoked) when it was reuse, else None.
    """
    raw = _redis().get(f"refresh_used:{payload['jti']}")
    if not raw:
        return None
    consumed_at, _, fid = raw.partition(":")
    if time.time() - float(consumed_at) <= grace_seconds:
        return None
    return fid, revoke_family(fid, _ttl(payload))


def record_reuse(user_id):
    """Log and audit a replayed refresh token (called once per family, when it is revoked)."""
    from flask import current_app, request

    from ..extensions import db
    from ..models.audit_log import AuditLog

    current_app.logger.warning("Refresh token replayed; revoked the token family for user %s", user_id)
    db.session.add(
        AuditLog(
            user_id=user_id,
            action="refresh_token_reuse",
            entity_type="auth",
            entity_id=user_id,
            ip_address=request.remote_addr,
            user_agent=request.user_agent.string,
        )
    )
    db.session.commit()
