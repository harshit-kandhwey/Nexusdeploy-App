"""Small hygiene fixes from the function-level audit: each had a defect that no existing test reached."""

import http.client
import logging
from unittest.mock import patch

import pytest

from src import extensions
from src.cli import smoke_test
from src.runtime import otel
from src.services import idempotency
from src.tasks.webhook_tasks import deliver_webhook

URLOPEN = "src.tasks.webhook_tasks._opener.open"


def test_the_otlp_endpoint_is_logged_without_its_password(monkeypatch, caplog):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://user:s3cret-pass@collector.example:4318")
    otel._enabled = False
    try:
        with (
            patch("opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter"),
            patch("opentelemetry.sdk.trace.export.BatchSpanProcessor"),
            patch("opentelemetry.trace.set_tracer_provider"),
            caplog.at_level(logging.INFO, logger=otel.logger.name),
        ):
            otel.setup_tracing()
    finally:
        otel._enabled = False
    assert "collector.example" in caplog.text
    assert "s3cret-pass" not in caplog.text


@pytest.mark.parametrize("target", ["file:///etc/", "ftp://10.0.0.1/", "data:text/plain,x", "gopher://10.0.0.1"])
def test_the_smoke_test_refuses_a_scheme_that_is_not_http(monkeypatch, target):
    monkeypatch.setenv("SMOKE_TEST_TARGET_URL", target)
    monkeypatch.setenv("SMOKE_USER", "probe")
    monkeypatch.setenv("SMOKE_PASSWORD", "x")
    with patch.object(smoke_test, "_OPENER") as opener:
        assert smoke_test.main() == 1
    opener.open.assert_not_called()


def test_the_smoke_test_opener_has_no_file_or_ftp_handler():
    names = {type(handler).__name__ for handler in smoke_test._OPENER.handlers}
    assert not names & {"FileHandler", "FTPHandler", "DataHandler"}


@pytest.mark.parametrize("error", [http.client.IncompleteRead(b"partial"), http.client.BadStatusLine("junk")])
def test_a_reply_cut_short_is_retried_like_a_connection_failure(app, error):
    app.config["WEBHOOK_URL"] = "https://example.com/hook"
    app.config["WEBHOOK_SECRET"] = None
    with app.app_context(), patch(URLOPEN, side_effect=error):
        with pytest.raises(ConnectionError):
            deliver_webhook("task.assigned", {"task_id": 1})


def test_an_unreadable_stored_value_is_not_a_reservation(app):
    with app.app_context():
        key = idempotency._cache_key(7, "POST /tasks", "k1")
        extensions.redis_client.set(key, "not json {", ex=30)
        try:
            assert idempotency.begin(7, "POST /tasks", "k1", {"title": "t"}) == (None, None)
        finally:
            extensions.redis_client.delete(key)
        extensions.redis_client.set(key, "[1, 2]", ex=30)
        try:
            assert idempotency.begin(7, "POST /tasks", "k1", {"title": "t"}) == (None, None)
        finally:
            extensions.redis_client.delete(key)


def test_unused_helpers_are_gone():
    from src.utils import pagination, validation

    assert not hasattr(validation, "require_fields")
    assert not hasattr(pagination, "paginate")
