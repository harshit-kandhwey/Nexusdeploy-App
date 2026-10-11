#!/usr/bin/env python3
"""Post-promotion smoke test.

Run as a one-off task (worker image, command override) inside the private
network, against the newly promoted slot's private address — a deployment
that keeps the public entry point disabled during promotion means that
address isn't reachable from a CI runner directly. See
Ephemeral-Deploy's docs/design-decisions.md#post-promotion-smoke-test (its own record of why
this check exists there).

Goes beyond `/health` (DB/Redis connectivity only): exercises the real
login route end-to-end — password verification, JWT signing, blueprint and
rate-limiter wiring. Login is read-only (no side effect), so this is safe
to run on every promoted deploy. It uses a dedicated probe account
(SMOKE_USER and SMOKE_PASSWORD, a developer), never the seed admin: the
probe credential is the only one this task holds.

Deliberately not run via an interactive exec-into-container command: the
API/worker images are distroless (no shell — see
#distroless-runtime-images), and an orchestrator's non-interactive exec
handling against a shell-less container is not a behavior this project has
verified. A one-shot command override (the same mechanism already proven
for `init_db`) avoids that uncertainty entirely.
"""

import ipaddress
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

TIMEOUT_SECONDS = 5


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would re-send the probe password to whatever host the response names: refuse them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener():
    """http and https only: build_opener() would add handlers for file:// and ftp://, and redirects are refused."""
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


_OPENER = _build_opener()


def _plain_http_allowed(target):
    """Plain http only to loopback, a private address, or localhost. A public host gets https."""
    host = urlsplit(target).hostname or ""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def _get(target, path):
    # target is an operator-supplied env var (the workflow resolves it from
    # the orchestrator's own task-discovery API), never end-user input.
    with _OPENER.open(f"{target}{path}", timeout=TIMEOUT_SECONDS) as resp:  # nosec B310
        return resp.status, resp.read()


def _post_json(target, path, payload):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{target}{path}",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _OPENER.open(req, timeout=TIMEOUT_SECONDS) as resp:  # nosec B310
        return resp.status, json.loads(resp.read())


def main():
    target = os.environ.get("SMOKE_TEST_TARGET_URL")
    probe_user = (os.environ.get("SMOKE_USER") or "").strip()
    probe_password = os.environ.get("SMOKE_PASSWORD")

    if not target:
        print("SMOKE_TEST_TARGET_URL not set — nothing to check")
        return 1
    if not probe_user:
        print("SMOKE_USER not set — the probe account is required (init_db creates it from the same variable)")
        return 1
    if not probe_password:
        print("SMOKE_PASSWORD not set — the probe account is required; the seed admin is never used here")
        return 1
    if urlsplit(target).scheme not in ("http", "https"):
        print("SMOKE_TEST_TARGET_URL must start with http:// or https://")
        return 1
    if urlsplit(target).scheme == "http" and not _plain_http_allowed(target):
        print("SMOKE_TEST_TARGET_URL must use https for a public host")
        return 1

    try:
        status, _ = _get(target, "/health")
        if status != 200:
            print(f"/health returned {status}")
            return 1

        status, body = _post_json(target, "/api/v1/auth/login", {"username": probe_user, "password": probe_password})
        if status != 200 or "access_token" not in body:
            print(f"/api/v1/auth/login returned {status}: {body}")
            return 1

        print("Smoke test passed: /health OK, probe login returned a valid access token")
        return 0
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError) as e:
        print(f"Smoke test failed: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
