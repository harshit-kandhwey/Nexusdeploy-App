"""
Login lockout with exponential backoff.

Failed logins are counted per username (lowercased, so `Alice` and `alice` share a counter)
in Redis. At LOGIN_LOCKOUT_THRESHOLD consecutive failures the name is locked, and every
further failure doubles the lock, from LOGIN_LOCKOUT_BASE_SECONDS up to LOGIN_LOCKOUT_MAX_SECONDS.
While locked, login is refused before the password is looked at, so a correct guess after the
lock starts gains the attacker nothing. A successful login clears the counter.

The counter is keyed by the name typed, not by the account, so an unknown username locks exactly
like a real one and the lockout does not reveal which usernames exist.

Redis keys (all expire on their own):
    login_fail:<username>   consecutive failures, expires LOGIN_LOCKOUT_MAX_SECONDS after the last one
    login_lock:<username>   present while locked; its TTL is the time left

Trade-off: anyone can lock a known username by failing on purpose. The lock is capped
(15 minutes by default) and per-IP rate limits still apply; a stricter design needs per-device
state the API does not have.
"""

from .. import extensions


def _redis():
    return extensions.redis_client


def name_key(username):
    return username.strip().lower()


def seconds_locked(username, log):
    """Seconds left on the lock, or 0. A Redis failure is logged and treated as not locked."""
    try:
        ttl = _redis().ttl(f"login_lock:{username}")
    except Exception:
        log.exception("Login lockout check failed; allowing the attempt")
        return 0
    return ttl if ttl and ttl > 0 else 0


def register_failure(username, threshold, base_seconds, max_seconds, log):
    """
    Count a failed login. Returns the lock duration in seconds if this failure locked the name,
    else 0.
    """
    if threshold <= 0:
        return 0
    try:
        r = _redis()
        fail_key = f"login_fail:{username}"
        # One transaction: a counter without its TTL would never expire and could lock the name for good.
        pipe = r.pipeline(transaction=True)
        pipe.incr(fail_key)
        pipe.expire(fail_key, max_seconds)
        failures = pipe.execute()[0]
        if failures < threshold:
            return 0
        duration = min(base_seconds * 2 ** (failures - threshold), max_seconds)
        r.set(f"login_lock:{username}", "1", ex=duration)
        return duration
    except Exception:
        log.exception("Could not record a failed login")
        return 0


def reset(username, log):
    try:
        _redis().delete(f"login_fail:{username}", f"login_lock:{username}")
    except Exception:
        log.exception("Could not clear the failed-login counter")
