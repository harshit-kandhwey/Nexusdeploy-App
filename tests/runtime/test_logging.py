"""
K1: LOG_FORMAT and LOG_LEVEL, JSON log lines carrying request and trace IDs, and the trace ID on audit rows.
"""

import io
import json
import logging

import pytest
from celery.signals import after_setup_logger
from opentelemetry.sdk.trace import TracerProvider

from src import create_app
from src.models.audit_log import AuditLog
from src.runtime import logs
from src.runtime.logs import JsonFormatter, configure_logging, parse_log_settings

tracer = TracerProvider().get_tracer("test")


@pytest.fixture
def json_lines():
    """A logger writing JsonFormatter output to a buffer; returns (logger, read_lines)."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(f"test.k1.{id(stream)}")
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    yield logger, lambda: stream.getvalue().splitlines()
    logger.removeHandler(handler)


# ── settings ─────────────────────────────────────────────────────────────────


def test_defaults_are_info_and_text():
    assert parse_log_settings({}) == ("INFO", "text", [])
    assert parse_log_settings({"LOG_LEVEL": "  ", "LOG_FORMAT": ""}) == ("INFO", "text", [])


def test_values_are_case_insensitive():
    assert parse_log_settings({"LOG_LEVEL": "debug", "LOG_FORMAT": " JSON "}) == ("DEBUG", "json", [])


def test_every_invalid_value_is_reported_at_once():
    _, _, errors = parse_log_settings({"LOG_LEVEL": "loud", "LOG_FORMAT": "xml"})

    assert len(errors) == 2
    assert "LOG_LEVEL" in errors[0] and "'loud'" in errors[0]
    assert "LOG_FORMAT" in errors[1] and "'xml'" in errors[1]


def test_an_invalid_setting_stops_startup(monkeypatch):
    monkeypatch.setenv("LOG_FORMAT", "xml")

    with pytest.raises(RuntimeError, match="(?s)Invalid logging settings.*LOG_FORMAT"):
        create_app("testing")


def test_the_settings_reach_the_app_config(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "warning")
    monkeypatch.setenv("LOG_FORMAT", "json")

    app = create_app("testing")

    assert (app.config["LOG_LEVEL"], app.config["LOG_FORMAT"]) == ("WARNING", "json")


def test_configure_logging_sets_level_and_format_on_a_bare_root_logger():
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    root.handlers = []
    try:
        configure_logging("DEBUG", "json")
        assert root.level == logging.DEBUG
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
    finally:
        root.handlers, root.level = saved_handlers, saved_level


# ── the JSON line ────────────────────────────────────────────────────────────


def test_a_record_is_one_json_object_per_line(json_lines):
    logger, lines = json_lines

    logger.warning("disk %s%% full", 91)

    (line,) = lines()
    entry = json.loads(line)
    assert (entry["level"], entry["message"], entry["logger"]) == ("WARNING", "disk 91% full", logger.name)
    assert entry["timestamp"].endswith("+00:00")


def test_a_newline_in_a_message_cannot_split_the_record(json_lines):
    logger, lines = json_lines

    logger.info('first\nsecond {"level": "forged"}')

    (line,) = lines()
    assert json.loads(line)["message"].startswith("first\nsecond")


def test_an_exception_is_one_field(json_lines):
    logger, lines = json_lines

    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("failed")

    (line,) = lines()
    assert "ValueError: boom" in json.loads(line)["exception"]


def test_the_request_id_is_included_inside_a_request_only(app, json_lines):
    logger, lines = json_lines

    logger.info("outside")
    with app.test_request_context("/live", headers={"X-Request-ID": "req-42"}):
        app.preprocess_request()
        logger.info("inside")

    outside, inside = (json.loads(line) for line in lines())
    assert "request_id" not in outside
    assert inside["request_id"] == "req-42"


def test_the_trace_and_span_ids_are_included_inside_a_span_only(json_lines):
    logger, lines = json_lines

    logger.info("outside")
    with tracer.start_as_current_span("work") as span:
        logger.info("inside")
        context = span.get_span_context()

    outside, inside = (json.loads(line) for line in lines())
    assert "trace_id" not in outside
    assert inside["trace_id"] == format(context.trace_id, "032x")
    assert inside["span_id"] == format(context.span_id, "016x")


def test_celery_task_fields_are_included(json_lines):
    logger, lines = json_lines

    logger.info("running", extra={"task_id": "abc", "task_name": "tasks.scan_attachment"})

    entry = json.loads(lines()[0])
    assert (entry["task_id"], entry["task_name"]) == ("abc", "tasks.scan_attachment")


# ── the worker's own handlers ────────────────────────────────────────────────


def _celery_logger():
    logger = logging.getLogger("test.k1.celery")
    logger.handlers = [logging.StreamHandler(io.StringIO())]
    return logger


def test_the_worker_handlers_are_restyled_when_the_format_is_json(app, monkeypatch):
    monkeypatch.setattr(logs, "_selected_format", "json")
    logger = _celery_logger()

    after_setup_logger.send(sender=None, logger=logger, loglevel=20, logfile=None, format="", colorize=False)

    assert isinstance(logger.handlers[0].formatter, JsonFormatter)


def test_the_worker_handlers_are_left_alone_when_the_format_is_text(app, monkeypatch):
    monkeypatch.setattr(logs, "_selected_format", "text")
    logger = _celery_logger()

    after_setup_logger.send(sender=None, logger=logger, loglevel=20, logfile=None, format="", colorize=False)

    assert logger.handlers[0].formatter is None


# ── the audit row ────────────────────────────────────────────────────────────


def _login(client):
    return client.post("/api/v1/auth/login", json={"username": "testuser", "password": "password123"})


def test_an_audit_row_records_the_trace_it_ran_in(client, auth_headers):
    with tracer.start_as_current_span("request") as span:
        _login(client)
        expected = format(span.get_span_context().trace_id, "032x")

    row = AuditLog.query.filter_by(action="login").order_by(AuditLog.id.desc()).first()
    assert row.trace_id == expected


def test_an_audit_row_has_no_trace_when_tracing_is_off(client, auth_headers):
    _login(client)

    row = AuditLog.query.filter_by(action="login").order_by(AuditLog.id.desc()).first()
    assert row.trace_id is None


def test_a_worker_signal_without_a_logger_is_ignored(app, monkeypatch):
    """Celery can fire the setup signals with logger=None; restyling must not fail on it."""
    monkeypatch.setattr(logs, "_selected_format", "json")

    after_setup_logger.send(sender=None, logger=None, loglevel=20, logfile=None, format="", colorize=False)
