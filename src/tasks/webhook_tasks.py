"""
G2: one outbound webhook path. No transactional outbox: the task is dispatched
from the request path after the database commit, exactly like the existing
notification emails (src/tasks/email_tasks.py). An outbox buys correctness
under a broker outage at the cost of a second table and a relay process; build
one only when a second consumer (an activity feed, a second webhook target)
actually needs it — dispatch-after-commit is what every other task in this
app already does, and a broker outage here is handled the same way it already
is for them: logged, not raised, and the HTTP request that made the change
still succeeds.
"""

import hashlib
import hmac
import http.client
import json
import time
import urllib.error
import urllib.request

from flask import current_app

from ..extensions import celery
from ..services import circuit_breaker
from ..utils.network import plain_http_allowed, scheme_of

TIMEOUT_SECONDS = 5
# 4xx statuses that mean "try again later", not "this request is wrong".
TRANSIENT_CLIENT_STATUSES = (408, 429)


class WebhookRejected(Exception):
    """The endpoint returned 3xx or 4xx: the payload, signature or URL is wrong, so retrying will not help."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Following a redirect would resend the signed body (and its X-Webhook-Signature header) to
    # wherever the endpoint points, and report "delivered" for a host that never got the event.
    # Returning None makes urllib raise HTTPError for the 3xx instead, which is recorded as a failure.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener():
    """
    An opener that speaks http and https only. build_opener() adds handlers for file:// and ftp://, so a
    WEBHOOK_URL of file:///etc/passwd would be read, not posted; UnknownHandler refuses every other scheme.
    """
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        _NoRedirect(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


_opener = _build_opener()


def _sign(secret, timestamp, body):
    """HMAC-SHA256 over "<timestamp>.<body>": the timestamp is signed, so a captured request cannot be replayed."""
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


@celery.task(name="tasks.deliver_webhook")
def deliver_webhook(event_type, payload):
    """
    POST {"event": event_type, "data": payload} to WEBHOOK_URL with an X-Webhook-Timestamp header (Unix
    seconds), HMAC-signed with WEBHOOK_SECRET (header X-Webhook-Signature: sha256=<hex> over
    "<timestamp>.<body>") when a secret is configured. Plain http only to a private host. A no-op, not an
    error, when WEBHOOK_URL is unset — the feature is off by default.

    Retried (with backoff, by the shared ReliableTask base every task already uses) on a
    connection failure, timeout, 5xx, 408 or 429 from the endpoint. Any other 4xx is treated as a bug in
    the payload or the receiver's own configuration, not a transient fault, and is not retried —
    it fails at once and is recorded like any other permanent task failure
    (extensions.record_dead_letter).
    """
    url = current_app.config.get("WEBHOOK_URL")
    if not url:
        return "WEBHOOK_URL not configured; nothing to deliver"

    scheme = scheme_of(url)
    if scheme != "https" and not (scheme == "http" and plain_http_allowed(url)):
        # The signed body and the secret-derived signature must not cross the public internet in clear.
        raise WebhookRejected("WEBHOOK_URL must be https, or http to a private or loopback host")

    body = json.dumps({"event": event_type, "data": payload}, default=str).encode("utf-8")
    timestamp = str(int(time.time()))
    headers = {"Content-Type": "application/json", "X-Webhook-Event": event_type, "X-Webhook-Timestamp": timestamp}
    secret = current_app.config.get("WEBHOOK_SECRET")
    if secret:
        headers["X-Webhook-Signature"] = "sha256=" + _sign(secret, timestamp, body)

    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    threshold = current_app.config["CIRCUIT_BREAKER_FAILURE_THRESHOLD"]
    open_seconds = current_app.config["CIRCUIT_BREAKER_OPEN_SECONDS"]
    # Only ConnectionError (a dead endpoint) trips the breaker; WebhookRejected (a 4xx) means
    # the endpoint responded, so it passes through guard() untouched.
    with circuit_breaker.guard("webhook", ConnectionError, threshold, open_seconds):
        try:
            # WEBHOOK_URL is admin-configured (src/config/__init__.py), never taken from a
            # request, so this isn't the SSRF/file:// vector bandit's B310 checks for.
            with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310
                status = response.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException) as exc:
            # Connection refused, DNS failure, TLS error, timeout, a reply cut short or malformed: worth retrying.
            raise ConnectionError(str(exc)) from exc

        # 408 and 429 are 4xx, but the endpoint asked to be tried again later: transient, like a 5xx.
        if status >= 500 or status in TRANSIENT_CLIENT_STATUSES:
            raise ConnectionError(f"webhook endpoint returned {status}")
        if status >= 300:
            raise WebhookRejected(f"webhook endpoint rejected the payload or redirected it: {status}")

    return f"delivered {event_type} ({status})"
