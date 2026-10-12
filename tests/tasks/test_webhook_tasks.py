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

URLOPEN = "src.tasks.webhook_tasks._opener.open"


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
    body, headers = kwargs["data"], kwargs["headers"]
    signed = headers["X-Webhook-Timestamp"].encode() + b"." + body
    assert headers["X-Webhook-Signature"] == "sha256=" + hmac.new(b"shh", signed, hashlib.sha256).hexdigest()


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


def _sent(app, url, secret="shh"):
    app.config["WEBHOOK_URL"] = url
    app.config["WEBHOOK_SECRET"] = secret
    with (
        app.app_context(),
        patch("src.tasks.webhook_tasks.urllib.request.Request") as mock_request,
        patch(URLOPEN, return_value=_response(200)) as mock_open,
    ):
        deliver_webhook("task.assigned", {"task_id": 1})
    return mock_request, mock_open


def test_every_delivery_carries_a_current_timestamp(app):
    import time

    mock_request, _ = _sent(app, "https://example.com/hook", secret=None)

    stamp = int(mock_request.call_args.kwargs["headers"]["X-Webhook-Timestamp"])
    assert abs(stamp - time.time()) < 5


def test_the_signature_covers_the_timestamp(app):
    """A captured request replayed with a fresh timestamp must fail verification."""
    from src.tasks.webhook_tasks import _sign

    body = b'{"event": "x"}'

    assert _sign("shh", "1000", body) != _sign("shh", "1001", body)
    assert _sign("shh", "1000", body) == hmac.new(b"shh", b"1000." + body, hashlib.sha256).hexdigest()


@pytest.mark.parametrize(
    "url", ["http://hooks.example.com/x", "ftp://example.com/x", "file:///etc/passwd", "example.com"]
)
def test_a_url_that_is_not_https_or_private_http_is_refused_before_any_request(app, url):
    app.config["WEBHOOK_URL"] = url
    app.config["WEBHOOK_SECRET"] = "shh"
    with app.app_context(), patch(URLOPEN) as mock_open:
        with pytest.raises(WebhookRejected, match="https"):
            deliver_webhook("task.assigned", {"task_id": 1})

    mock_open.assert_not_called()


@pytest.mark.parametrize(
    "url", ["http://localhost:9000/x", "http://127.0.0.1/x", "http://10.1.2.3/x", "http://192.168.0.5/x"]
)
def test_plain_http_is_allowed_to_a_private_host(app, url):
    _, mock_open = _sent(app, url)

    mock_open.assert_called_once()


def test_the_opener_cannot_read_local_files():
    """build_opener() would have handled file://; the webhook opener must not."""
    from src.tasks.webhook_tasks import _opener

    with pytest.raises(urllib.error.URLError):
        _opener.open("file:///etc/hostname", timeout=1)


@pytest.mark.parametrize("status", [408, 429])
def test_request_timeout_and_too_many_requests_are_retried_like_a_5xx(app, status):
    """The endpoint answered, but asked to be tried again later: transient, not a permanent rejection."""
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with app.app_context(), patch(URLOPEN, return_value=_response(status)):
        with pytest.raises(ConnectionError, match=str(status)):
            deliver_webhook("task.assigned", {"task_id": 1})


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 422])
def test_the_other_4xx_statuses_are_still_permanent(app, status):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with app.app_context(), patch(URLOPEN, return_value=_response(status)):
        with pytest.raises(WebhookRejected):
            deliver_webhook("task.assigned", {"task_id": 1})


def test_an_upper_case_https_scheme_is_delivered(app):
    mock_request, mock_open = _sent(app, "HTTPS://hooks.example.com/hook")

    assert mock_open.called


def test_an_upper_case_plain_http_scheme_to_a_public_host_is_still_rejected(app):
    app.config["WEBHOOK_URL"] = "HTTP://hooks.example.com/hook"
    with app.app_context(), patch(URLOPEN) as mock_open:
        with pytest.raises(WebhookRejected):
            deliver_webhook("task.assigned", {"task_id": 1})
    assert not mock_open.called
