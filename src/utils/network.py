"""Small network helpers shared by the app and its one-shot tasks."""

import ipaddress
from urllib.parse import urlsplit


def plain_http_allowed(url):
    """True when `url` may use plain http: localhost, a loopback or a private address. A public host needs https."""
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private
