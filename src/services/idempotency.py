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

A finished response is kept for DEFAULT_TTL_SECONDS. While the first request is
still running its key is only reserved, for IN_PROGRESS_TTL_SECONDS: a second
request with the same key and body in that time raises IdempotencyInProgress
(the API answers 409 "request in progress") instead of running again and
creating the resource twice. The reservation is short so a request that dies
does not hold its key for a day, and a request that ends without a created
resource calls release() so the client can correct it and retry.
"""

import hashlib
import json
import logging

from .. import extensions

logger = logging.getLogger(__name__)

KEY_PREFIX = "idempotency"
DEFAULT_TTL_SECONDS = 24 * 3600
# How long a key stays reserved with no finished response: longer than a request takes, short enough that a
# crashed one frees its key soon.
IN_PROGRESS_TTL_SECONDS = 60


class IdempotencyConflict(Exception):
    """The same Idempotency-Key was reused with a different request body."""


class IdempotencyInProgress(Exception):
    """The same Idempotency-Key and body are being processed by a request that has not finished."""


def _redis():
    return extensions.redis_client


def _cache_key(user_id, route, idempotency_key):
    return f"{KEY_PREFIX}:{user_id}:{route}:{idempotency_key}"


def _fingerprint(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def begin(user_id, route, idempotency_key, body, ttl_seconds=IN_PROGRESS_TTL_SECONDS):
    """
    Reserve idempotency_key for this (user, route, body). Returns (status, response_body)
    of an already-finished response to replay, or (None, None) if the caller should process
    the request normally (and must call finish() once it has a response).

    Raises IdempotencyConflict if the same key was already used with a different body, and
    IdempotencyInProgress if it is being processed right now.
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

    try:
        record = json.loads(raw)
        stored_fingerprint = record.get("fingerprint")
    except (ValueError, AttributeError):
        return None, None  # an unreadable value is no reservation; the request runs as if the key were unseen
    if stored_fingerprint != fingerprint:
        raise IdempotencyConflict()
    if "status" not in record:
        raise IdempotencyInProgress()  # reserved by a request that has not finished yet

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


# Delete the key only while it is still a bare reservation (a finished record carries "status"). Redis runs a
# script without interleaving other commands, so a response another request finishes in between is never removed.
_RELEASE_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if raw and not string.find(raw, '"status"', 1, true) then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def release(user_id, route, idempotency_key):
    """
    Give the key back after a request that created nothing (a 4xx, an error), so the client can retry it.
    A finished response is never removed. Redis trouble is ignored: the reservation then simply expires.
    """
    client = _redis()
    if client is None:
        return
    key = _cache_key(user_id, route, idempotency_key)
    try:
        # One script, so nothing can finish the key between the read and the delete.
        client.eval(_RELEASE_SCRIPT, 1, key)
    except Exception:
        logger.warning("could not release the idempotency key for %s; it expires by itself", route)
