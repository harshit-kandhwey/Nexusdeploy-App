"""
G6: Idempotency-Key support for POST create endpoints, so a client can safely
retry a create after a timeout or a dropped connection without creating the
resource twice.

Backed by Redis, keyed per user and route so one client's key cannot replay
another's response or collide with the same key used on a different route.
A Redis outage fails open: begin() returns as if the key were unseen, so the
request is processed exactly as it would be without this feature at all
(the same trade-off already made for rate limiting; unlike the JWT blocklist,
idempotency is a convenience, not an access control).

A finished response is kept for DEFAULT_TTL_SECONDS. A concurrent second
request reusing a key whose first request has not finished yet is also
treated as unseen (state stays reserved but unfinished) rather than blocked:
the odds of two truly concurrent retries with the same client-chosen key are
low, and treating it as unseen just means, at worst, the resource is created
twice — no worse than not having this feature.
"""

import hashlib
import json
import logging

from .. import extensions

logger = logging.getLogger(__name__)

KEY_PREFIX = "idempotency"
DEFAULT_TTL_SECONDS = 24 * 3600


class IdempotencyConflict(Exception):
    """The same Idempotency-Key was reused with a different request body."""


def _redis():
    return extensions.redis_client


def _cache_key(user_id, route, idempotency_key):
    return f"{KEY_PREFIX}:{user_id}:{route}:{idempotency_key}"


def _fingerprint(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def begin(user_id, route, idempotency_key, body, ttl_seconds=DEFAULT_TTL_SECONDS):
    """
    Reserve idempotency_key for this (user, route, body). Returns (status, response_body)
    of an already-finished response to replay, or (None, None) if the caller should process
    the request normally (and must call finish() once it has a response).

    Raises IdempotencyConflict if the same key was already used with a different body.
    """
    client = _redis()
    if client is None:
        return None, None

    key = _cache_key(user_id, route, idempotency_key)
    fingerprint = _fingerprint(body)
    try:
        reserved = client.set(key, json.dumps({"fingerprint": fingerprint}), nx=True, ex=ttl_seconds)
        if reserved:
            return None, None
        raw = client.get(key)
    except Exception:
        return None, None

    if raw is None:
        return None, None  # the reservation expired between the failed NX and this read

    record = json.loads(raw)
    if record.get("fingerprint") != fingerprint:
        raise IdempotencyConflict()
    if "status" not in record:
        return None, None  # reserved by a request that has not finished yet

    return record["status"], record["body"]


def finish(user_id, route, idempotency_key, body, status, response_body, ttl_seconds=DEFAULT_TTL_SECONDS):
    """Store the finished response so a retry with the same key replays it instead of re-running."""
    client = _redis()
    if client is None:
        return
    key = _cache_key(user_id, route, idempotency_key)
    record = {"fingerprint": _fingerprint(body), "status": status, "body": response_body}
    try:
        client.set(key, json.dumps(record), ex=ttl_seconds)
    except Exception:
        # The reservation stays unfinished, so a retry with this key runs the request again instead of
        # replaying it. Worth knowing about; the key and body are left out of the log on purpose.
        logger.exception("could not store the finished response for %s; a retry will run again", route)
