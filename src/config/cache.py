import os
from urllib.parse import urlparse, urlunparse


def _get_ratelimit_redis_url(default="redis://localhost:6379/1"):
    """RATELIMIT_REDIS_URL, else REDIS_URL with its index replaced by /1, else `default` (None in production)."""
    ratelimit_redis_url = os.environ.get("RATELIMIT_REDIS_URL")
    if ratelimit_redis_url:
        return ratelimit_redis_url

    redis_url = os.environ.get("REDIS_URL")
    if redis_url:
        parsed = urlparse(redis_url)
        # A Redis URL's path IS the database index ("/0"), so isolating rate
        # limits on DB 1 means REPLACING that segment, not appending to it.
        # Appending turned "redis://host:6379/0" into "redis://host:6379/0/1",
        # a path of "/0/1" that is not a valid database selector.
        return urlunparse(
            (
                parsed.scheme,
                parsed.netloc,
                "/1",
                parsed.params,
                parsed.query,
                parsed.fragment,
            )
        )

    return default
