"""
Circuit breaker for external calls: src/adapters/email/smtp.py, src/adapters/storage/s3.py,
src/tasks/webhook_tasks.py. State is a pair of Redis keys per named breaker, shared across
every gunicorn/Celery worker process the same way login lockout (services/lockout.py) is:

    cb_fail:<name>   consecutive-failure counter, expires `open_seconds` after the last failure
    cb_open:<name>   present while the breaker is open; its TTL is the cooldown left

While cb_open:<name> exists, guard() raises immediately without attempting the call, so an
outage stops paying a full connect/read timeout (up to 60s for boto3, blocking a request
thread) on every request or task retry. When the key expires, the next call is a live trial:
success clears both keys, another failure re-opens the breaker for another `open_seconds`. No
separate half-open state is tracked; a handful of concurrent trials after expiry is an
acceptable cost at this app's scale.

A Redis outage must not add a second point of failure on top of the one being guarded against:
every function here fails open (behaves as closed / does nothing) if Redis itself is
unreachable, exactly like the rate limiter and login lockout already do.
"""

import contextlib
import logging

from .. import extensions

logger = logging.getLogger(__name__)


def _redis():
    # Looked up on every call: the client is created when the app is built, after this module is imported.
    return extensions.redis_client


def is_open(name):
    try:
        return bool(_redis().exists(f"cb_open:{name}"))
    except Exception:
        logger.exception("Circuit breaker state check failed for %r; treating as closed", name)
        return False


def record_failure(name, threshold, open_seconds):
    if threshold <= 0:
        return
    try:
        r = _redis()
        fail_key = f"cb_fail:{name}"
        # One transaction: a counter without its TTL would never expire, and failures from weeks apart
        # would add up to the threshold.
        pipe = r.pipeline(transaction=True)
        pipe.incr(fail_key)
        pipe.expire(fail_key, open_seconds)
        failures = pipe.execute()[0]
        if failures >= threshold:
            r.set(f"cb_open:{name}", "1", ex=open_seconds)
    except Exception:
        logger.exception("Could not record a circuit breaker failure for %r", name)


def record_success(name):
    try:
        _redis().delete(f"cb_fail:{name}", f"cb_open:{name}")
    except Exception:
        logger.exception("Could not clear the circuit breaker state for %r", name)


@contextlib.contextmanager
def guard(name, error_cls, threshold, open_seconds):
    """
    Wrap one external call. Raises error_cls immediately, without attempting the call, while
    the breaker is open. An error_cls raised inside the block counts as a failure and reopens
    (or keeps open) the breaker; any other exception (a 4xx WebhookRejected, for instance — the
    endpoint responded, so the connection itself is fine) passes through untouched, neither a
    failure nor a success.
    """
    if is_open(name):
        raise error_cls(f"circuit {name!r} is open; skipping the call")
    try:
        yield
    except error_cls:
        record_failure(name, threshold, open_seconds)
        raise
    else:
        record_success(name)
