"""
G2: the one webhook path — a no-op when unconfigured, HMAC-signed when a secret is set,
retried (via the shared ReliableTask base) on a transient fault or 5xx, not retried on 4xx.

@celery.task-decorated functions remain synchronously callable without a broker — calling
deliver_webhook directly (not .delay()) is how this is unit tested, same as email_tasks.
"""

import hashlib
import hmac
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from src.services import circuit_breaker
from src.tasks.webhook_tasks import WebhookRejected, deliver_webhook

URLOPEN = "src.tasks.webhook_tasks.urllib.request.urlopen"


def _response(status):
    resp = MagicMock()
    resp.status = status
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


@pytest.fixture(autouse=True)
def _clean_webhook_circuit(app):
    """
    These tests run against the real test Redis (the `app` fixture), which several other
    tests' circuit-breaker keys could also land on and which survives between runs (see
    repo-environment-traps memory). Start and end each test with the "webhook" breaker
    closed so a run's failures never accumulate into the next one.
    """
    with app.app_context():
        circuit_breaker.record_success("webhook")
        yield
        circuit_breaker.record_success("webhook")


def test_no_url_configured_is_a_no_op(app):
    app.config["WEBHOOK_URL"] = None
    with app.app_context(), patch(URLOPEN) as mock_open:
        result = deliver_webhook("task.assigned", {"task_id": 1})
    assert "not configured" in result
    mock_open.assert_not_called()


def test_successful_delivery_returns_the_status(app):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with app.app_context(), patch(URLOPEN, return_value=_response(200)):
        result = deliver_webhook("task.assigned", {"task_id": 1})
    assert "delivered" in result and "200" in result


def test_no_secret_configured_sends_no_signature_header(app):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with (
        app.app_context(),
        patch("src.tasks.webhook_tasks.urllib.request.Request") as mock_request,
        patch(URLOPEN, return_value=_response(200)),
    ):
        deliver_webhook("task.assigned", {"task_id": 1})
    _, kwargs = mock_request.call_args
    assert "X-Webhook-Signature" not in kwargs["headers"]


def test_secret_configured_signs_the_body(app):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = "shh"
    with (
        app.app_context(),
        patch("src.tasks.webhook_tasks.urllib.request.Request") as mock_request,
        patch(URLOPEN, return_value=_response(200)),
    ):
        deliver_webhook("task.assigned", {"task_id": 1})
    _, kwargs = mock_request.call_args
    body = kwargs["data"]
    expected = "sha256=" + hmac.new(b"shh", body, hashlib.sha256).hexdigest()
    assert kwargs["headers"]["X-Webhook-Signature"] == expected


def test_5xx_raises_connection_error_so_it_is_retried(app):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with app.app_context(), patch(URLOPEN, return_value=_response(503)):
        with pytest.raises(ConnectionError):
            deliver_webhook("task.assigned", {"task_id": 1})


def test_4xx_raises_webhook_rejected_so_it_is_not_retried(app):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with app.app_context(), patch(URLOPEN, return_value=_response(422)):
        with pytest.raises(WebhookRejected):
            deliver_webhook("task.assigned", {"task_id": 1})


def test_connection_failure_raises_connection_error_so_it_is_retried(app):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with app.app_context(), patch(URLOPEN, side_effect=urllib.error.URLError("connection refused")):
        with pytest.raises(ConnectionError):
            deliver_webhook("task.assigned", {"task_id": 1})


def test_http_error_status_is_read_from_the_exception(app):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    err = urllib.error.HTTPError("https://example.com/hook", 500, "Internal Server Error", {}, None)
    with app.app_context(), patch(URLOPEN, side_effect=err):
        with pytest.raises(ConnectionError):
            deliver_webhook("task.assigned", {"task_id": 1})


def test_breaker_opens_after_threshold_and_skips_urlopen(app):
    """Once CIRCUIT_BREAKER_FAILURE_THRESHOLD consecutive connection failures have
    happened, the next call must not even attempt urlopen — proves the breaker,
    not just the retry, is what is being exercised."""
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    app.config["CIRCUIT_BREAKER_FAILURE_THRESHOLD"] = 2
    app.config["CIRCUIT_BREAKER_OPEN_SECONDS"] = 60
    with app.app_context(), patch(URLOPEN, side_effect=urllib.error.URLError("connection refused")) as mock_open:
        for _ in range(2):
            with pytest.raises(ConnectionError):
                deliver_webhook("task.assigned", {"task_id": 1})
        assert mock_open.call_count == 2

        with pytest.raises(ConnectionError, match="circuit"):
            deliver_webhook("task.assigned", {"task_id": 1})
        assert mock_open.call_count == 2  # breaker skipped the third attempt


def test_4xx_does_not_count_toward_opening_the_breaker(app):
    """A WebhookRejected means the endpoint responded: it must not be treated as
    the connectivity failure the breaker watches for."""
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    app.config["CIRCUIT_BREAKER_FAILURE_THRESHOLD"] = 1
    with app.app_context(), patch(URLOPEN, return_value=_response(422)) as mock_open:
        for _ in range(3):
            with pytest.raises(WebhookRejected):
                deliver_webhook("task.assigned", {"task_id": 1})
        assert mock_open.call_count == 3  # never skipped: the breaker never opened
