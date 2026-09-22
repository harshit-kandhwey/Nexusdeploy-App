import os
from urllib.parse import urlparse, urlunparse


def _get_cors_origins():
    """
    Comma-separated allowlist of browser origins, e.g.
        CORS_ORIGINS=https://console.example.com,https://admin.example.com

    Default is an empty list — no cross-origin browser access. The monitoring
    console is served same-origin through the nginx reverse proxy, so it needs
    no CORS grant. A bare CORS() would send Access-Control-Allow-Origin: * on an
    authenticated API, which is what we are avoiding here.
    """
    raw = os.environ.get("CORS_ORIGINS", "")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def parse_trusted_proxy_count(raw):
    """
    Number of reverse proxies in front of the app whose forwarded headers are
    trusted. Unset or empty means 0: forwarded headers are ignored, so a client
    cannot pick its own address. Anything but a non-negative integer raises
    ValueError, so a typo never silently widens (or drops) the trust.
    """
    if raw is None or raw.strip() == "":
        return 0
    try:
        count = int(raw.strip())
    except ValueError:
        raise ValueError(f"TRUSTED_PROXY_COUNT must be a non-negative integer, got {raw!r}") from None
    if count < 0:
        raise ValueError(f"TRUSTED_PROXY_COUNT must be a non-negative integer, got {raw!r}")
    return count


def parse_metrics_port(raw):
    """
    METRICS_PORT: an internal port on which the gunicorn master serves /metrics.
    None (unset or empty) keeps /metrics on the public port. Anything but an
    integer in 1024..65535 other than 5000 raises ValueError.
    """
    if raw is None or raw.strip() == "":
        return None
    try:
        port = int(raw.strip())
    except ValueError:
        raise ValueError(f"METRICS_PORT must be an integer, got {raw!r}") from None
    if not 1024 <= port <= 65535 or port == 5000:
        raise ValueError(f"METRICS_PORT must be between 1024 and 65535 and not 5000, got {port}")
    return port


def redact_url(url):
    """
    Mask the password in a URL so it is safe to log.

    Redis/DB URLs carry credentials in the netloc; a deployed environment's
    log aggregator retains whatever we print, so never log one raw.
    """
    if not url:
        return repr(url)
    try:
        parsed = urlparse(url)
    except ValueError:
        return "<unparseable>"
    if parsed.password:
        netloc = parsed.netloc.replace(f":{parsed.password}@", ":***@", 1)
        parsed = parsed._replace(netloc=netloc)
    return urlunparse(parsed)
