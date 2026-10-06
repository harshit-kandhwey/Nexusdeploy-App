"""
Login lockout with exponential backoff.

Failed logins are counted twice, in Redis, by the username typed (lowercased, so `Alice` and `alice` share a
counter):

    per client address and username   LOGIN_LOCKOUT_THRESHOLD consecutive failures lock that address out of
                                      that name. Someone failing on purpose from their own address locks only
                                      themselves, never the account's owner logging in from elsewhere.
    per username, any address         LOGIN_LOCKOUT_NAME_THRESHOLD failures (a larger number) lock the name for
                                      everyone, which stops a guesser who spreads attempts over many addresses.

Each lock doubles with every further failure, from LOGIN_LOCKOUT_BASE_SECONDS up to LOGIN_LOCKOUT_MAX_SECONDS.
While locked, login is refused before the password is looked at, so a correct guess after the lock starts
gains the attacker nothing. A successful login clears the counters it can reach (its own address and the name).

The counters are keyed by the name typed, not by the account, so an unknown username locks exactly like a real
one and the lockout does not reveal which usernames exist.

Redis keys (all expire on their own):
    login_fail_ip:<address>:<username>, login_lock_ip:<address>:<username>   the per-address pair
    login_fail:<username>, login_lock:<username>                             the name for every address
    (a fail key expires LOGIN_LOCKOUT_MAX_SECONDS after the last failure; a lock key's TTL is the time left)

Trade-off: with LOGIN_LOCKOUT_NAME_THRESHOLD failures from many addresses anyone can still lock a known username
for everyone; that number is deliberately high, the lock is capped (15 minutes by default) and per-IP rate
limits still apply. 0 turns the all-address lock off.
"""

from .. import extensions


def _redis():
    return extensions.redis_client


def name_key(username):
    return username.strip().lower()


def _scopes(username, address):
    """(fail key, lock key) for the per-address pair and for the name."""
    return (
        (f"login_fail_ip:{address}:{username}", f"login_lock_ip:{address}:{username}"),
        (f"login_fail:{username}", f"login_lock:{username}"),
    )


def seconds_locked(username, address, log):
    """Seconds left on the longer of the two locks, or 0. A Redis failure is logged and treated as not locked."""
    try:
        r = _redis()
        left = [r.ttl(lock_key) for _, lock_key in _scopes(username, address)]
    except Exception:
        log.exception("Login lockout check failed; allowing the attempt")
        return 0
    return max([ttl for ttl in left if ttl and ttl > 0] or [0])


def _count(r, fail_key, lock_key, threshold, base_seconds, max_seconds):
    """Count one failure under a key pair; the lock duration if it locked, else 0."""
    # One transaction: a counter without its TTL would never expire and could lock the name for good.
    pipe = r.pipeline(transaction=True)
    pipe.incr(fail_key)
    pipe.expire(fail_key, max_seconds)
    failures = pipe.execute()[0]
    if failures < threshold:
        return 0
    duration = min(base_seconds * 2 ** (failures - threshold), max_seconds)
    r.set(lock_key, "1", ex=duration)
    return duration


def register_failure(username, address, thresholds, base_seconds, max_seconds, log):
    """
    Count a failed login against the address-and-name pair and against the name. `thresholds` is
    (pair threshold, name threshold); a threshold of 0 turns that scope off. Returns the longest lock this
    failure set, or 0.
    """
    locked = 0
    try:
        r = _redis()
        for (fail_key, lock_key), threshold in zip(_scopes(username, address), thresholds):
            if threshold > 0:
                locked = max(locked, _count(r, fail_key, lock_key, threshold, base_seconds, max_seconds))
        return locked
    except Exception:
        log.exception("Could not record a failed login")
        return 0


def reset(username, address, log):
    """Clear the counters and locks of this address-and-name pair and of the name."""
    try:
        keys = [key for pair in _scopes(username, address) for key in pair]
        _redis().delete(*keys)
    except Exception:
        log.exception("Could not clear the failed-login counter")
