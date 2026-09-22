"""Shared behaviour every EmailBackend implementation must satisfy. Runs
against ConsoleEmailBackend always, and against SMTPEmailBackend when
SMTP_TEST_HOST points at a reachable SMTP catcher (MailHog in CI; unset and
skipped in an ordinary local run)."""

import json
import os
import smtplib
import urllib.error
import urllib.request
import uuid

import pytest

from src.adapters.email.console import ConsoleEmailBackend


def _smtp_backend():
    host = os.environ.get("SMTP_TEST_HOST")
    if not host:
        pytest.skip("SMTP_TEST_HOST not set; no SMTP catcher to test against")

    port = int(os.environ.get("SMTP_TEST_PORT", "1025"))
    try:
        with smtplib.SMTP(host, port, timeout=2):
            pass
    except OSError as e:
        pytest.skip(f"cannot reach {host}:{port}: {e}")

    from src.adapters.email.smtp import SMTPEmailBackend

    return SMTPEmailBackend(host=host, port=port, from_addr="test@nexusdeploy.local")


@pytest.fixture(params=["console", "smtp"])
def backend(request):
    if request.param == "console":
        return ConsoleEmailBackend()
    return _smtp_backend()


def test_send_does_not_raise(backend):
    backend.send("someone@example.com", "Subject", "Body")


def test_smtp_backend_delivers_to_the_catcher():
    """Beyond send() not raising: confirm the message actually arrived, via
    MailHog's own API. Skipped unless both the SMTP port and the API are given."""
    host = os.environ.get("SMTP_TEST_HOST")
    api_base = os.environ.get("SMTP_TEST_API")
    if not host or not api_base:
        pytest.skip("SMTP_TEST_HOST/SMTP_TEST_API not set; no MailHog to verify delivery against")

    backend = _smtp_backend()
    subject = f"contract-test-{uuid.uuid4()}"
    backend.send("someone@example.com", subject, "Body text")

    try:
        with urllib.request.urlopen(f"{api_base}/api/v2/messages", timeout=5) as resp:
            messages = json.load(resp)["items"]
    except urllib.error.URLError as e:
        pytest.skip(f"cannot reach {api_base}: {e}")

    subjects = [m["Content"]["Headers"]["Subject"][0] for m in messages]
    assert subject in subjects
