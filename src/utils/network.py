"""Small network helpers shared by the app and its one-shot tasks."""

import ipaddress
from urllib.parse import urlsplit

# DNS suffixes that only resolve inside a private network (RFC 6762 .local, the Kubernetes cluster domain, the
# conventional .internal and .lan, RFC 8375 home.arpa). A name is classified by its text, not by resolving it.
_PRIVATE_SUFFIXES = (".internal", ".local", ".localdomain", ".lan", ".svc", ".home.arpa")


def host_is_private(host):
    """
    True when `host` cannot be a public server: no host (a local socket or the default), localhost, a loopback
    or private address, a bare service name with no dot (a compose, Kubernetes or ECS service name) or a name
    under a private DNS suffix. Anything else, including a cloud provider's public DNS name, is public: such a
    name needs TLS. The address rule is plain_http_allowed's plus bare and private-suffix names, with one
    difference on purpose: a link-local address (169.254.0.0/16, fe80::/10) is private here, because a Redis,
    SMTP or clamd service may sit on one, while plain_http_allowed refuses it (the cloud metadata endpoint
    169.254.169.254 lives there and a webhook must not be pointed at it in clear text).
    """
    name = (host or "").strip().lower().rstrip(".")
    if not name or name == "localhost":
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return "." not in name or name.endswith(_PRIVATE_SUFFIXES)
    return address.is_loopback or address.is_private


def plaintext_redis_to_public_host(url):
    """True for a ``redis://`` URL (no TLS) whose host is not private; ``rediss://``, sockets and others are not."""
    if not isinstance(url, str) or not url.lower().startswith("redis://"):
        return False
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return False
    return not host_is_private(host)


def scheme_of(url):
    """The URL scheme in lower case: schemes are case-insensitive (RFC 3986), so HTTPS://host is https."""
    return urlsplit(url).scheme.lower()


def plain_http_allowed(url):
    """
    True when `url` may use plain http: localhost, a loopback or a private address. A public host needs https.
    A link-local address (169.254.0.0/16, fe80::/10) is refused although Python counts it as private: the cloud
    metadata endpoint 169.254.169.254 lives there, and a webhook must not be pointed at it in clear text.
    """
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_link_local:
        return False
    return address.is_loopback or address.is_private
