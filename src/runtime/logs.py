"""
Log format and level, from LOG_FORMAT and LOG_LEVEL.

    LOG_FORMAT   text (default) or json. json writes one object per line, so an aggregator can
                 index request_id and trace_id without a parsing rule.
    LOG_LEVEL    DEBUG, INFO (default), WARNING, ERROR or CRITICAL.

This module imports nothing from the app, so gunicorn.conf.py can load it by file path before
the app exists and give gunicorn's own access and error logs the same format.
"""

import copy
import json
import logging
import re
import sys
import traceback
from datetime import datetime, timezone

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
FORMATS = ("text", "json")
TEXT_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s"

# Set by configure_logging, read by the Celery hooks (which run later, when the worker
# starts and installs its own handlers).
_selected_format = "text"
_celery_hooks_installed = False


def parse_log_settings(environ):
    """Return (level name, format, [error messages]); every invalid value is reported, none defaulted."""
    errors = []
    level = (environ.get("LOG_LEVEL") or "").strip().upper() or "INFO"
    if level not in LEVELS:
        errors.append(f"LOG_LEVEL must be one of {', '.join(LEVELS)}, got {environ.get('LOG_LEVEL')!r}")
    fmt = (environ.get("LOG_FORMAT") or "").strip().lower() or "text"
    if fmt not in FORMATS:
        errors.append(f"LOG_FORMAT must be one of {', '.join(FORMATS)}, got {environ.get('LOG_FORMAT')!r}")
    return level, fmt, errors


def current_trace_ids():
    """(trace_id, span_id) of the active OpenTelemetry span as hex strings, or (None, None)."""
    from opentelemetry import trace

    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None, None
    return format(context.trace_id, "032x"), format(context.span_id, "016x")


def current_trace_id():
    return current_trace_ids()[0]


class JsonFormatter(logging.Formatter):
    """One JSON object per record. A newline in a message or a traceback is escaped, so it cannot split a record."""

    def format(self, record):
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # request_id comes from the record factory in platform/request_id.py; "-" means outside a request.
        request_id = getattr(record, "request_id", None)
        if request_id and request_id != "-":
            entry["request_id"] = request_id
        trace_id, span_id = current_trace_ids()
        if trace_id:
            entry["trace_id"], entry["span_id"] = trace_id, span_id
        for name in ("task_id", "task_name"):  # set by Celery's task logger
            value = getattr(record, name, None)
            if value:
                entry[name] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            entry["stack"] = self.formatStack(record.stack_info)
        return json.dumps(entry, default=str)


_CONTROL = re.compile("[\x00-\x1f\x7f]")
_NAMED_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def escape_control_characters(text):
    """`text` with newlines, tabs and other control characters written out as \\n, \\t and \\xNN."""
    return _CONTROL.sub(lambda m: _NAMED_ESCAPES.get(m.group(), "\\x%02x" % ord(m.group())), text)


class TextFormatter(logging.Formatter):
    """
    The text format with the message's control characters escaped: a user-controlled value that reaches
    a log message must not be able to end the line and start a forged one. A traceback keeps its own
    line breaks, since those are the interpreter's, not the user's.
    """

    def __init__(self):
        super().__init__(TEXT_FORMAT)

    def format(self, record):
        safe = copy.copy(record)  # other handlers still get the original record
        safe.msg = escape_control_characters(record.getMessage())
        safe.args = None
        return super().format(safe)

    def formatException(self, exc_info):
        """
        The traceback with each exception's own "Type: message" text escaped. The frames and code lines are the
        interpreter's, but a message is often built from user input and must not end the line either.
        """
        text = super().formatException(exc_info)
        error = exc_info[1]
        seen = set()
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            described = "".join(traceback.format_exception_only(type(error), error)).rstrip("\n")
            escaped = escape_control_characters(described)
            if escaped != described:
                text = text.replace(described, escaped)
            error = error.__cause__ or error.__context__
        return text


def make_formatter(fmt):
    return JsonFormatter() if fmt == "json" else TextFormatter()


def configure_logging(level="INFO", fmt="text"):
    """
    Configure the root logger. Like logging.basicConfig it does nothing when the root logger
    already has handlers (gunicorn's, or a test runner's), which then keep their own format.
    """
    global _selected_format
    _selected_format = fmt
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(make_formatter(fmt))
    logging.basicConfig(level=getattr(logging, level), handlers=[handler])
    _install_celery_hooks()


def _install_celery_hooks():
    """Celery replaces the root logger's handlers when a worker starts; restyle the ones it installs."""
    global _celery_hooks_installed
    if _celery_hooks_installed:
        return
    from celery.signals import after_setup_logger, after_setup_task_logger

    def restyle(logger=None, **kwargs):
        if logger is None or _selected_format != "json":
            return
        for handler in logger.handlers:
            handler.setFormatter(JsonFormatter())

    after_setup_logger.connect(restyle, weak=False)
    after_setup_task_logger.connect(restyle, weak=False)
    _celery_hooks_installed = True


def gunicorn_logconfig(level):
    """A dictConfig that gives gunicorn's error and access logs, and the app's root logger, the JSON format."""

    def stream(name):
        return {"class": "logging.StreamHandler", "formatter": "json", "stream": f"ext://sys.{name}"}

    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"json": {"()": JsonFormatter}},
        "handlers": {
            "console": stream("stderr"),
            "error_console": stream("stderr"),
            "access_console": stream("stdout"),
        },
        "root": {"level": level, "handlers": ["console"]},
        "loggers": {
            "gunicorn.error": {"level": level, "handlers": ["error_console"], "propagate": False},
            "gunicorn.access": {"level": "INFO", "handlers": ["access_console"], "propagate": False},
        },
    }
