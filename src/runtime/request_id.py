"""Per-request correlation ID: accepted or generated, echoed, logged and stored on audit rows."""

import logging
import re
import uuid

from flask import g, has_request_context, request

from .logs import TEXT_FORMAT as LOG_FORMAT  # noqa: F401  (re-exported: the text format lives beside the JSON one)

HEADER = "X-Request-ID"
# Only characters that are safe in a log line and a header; anything else is replaced,
# so a client cannot inject newlines or forge log fields through the ID.
_VALID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_factory_installed = False


def current_request_id():
    """The active request's ID, or None outside a request."""
    if has_request_context():
        return g.get("request_id")
    return None


def _install_log_record_factory():
    global _factory_installed
    if _factory_installed:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        record.request_id = current_request_id() or "-"
        return record

    logging.setLogRecordFactory(factory)
    _factory_installed = True


def init_request_id(app):
    _install_log_record_factory()

    @app.before_request
    def assign_request_id():
        supplied = request.headers.get(HEADER, "")
        g.request_id = supplied if _VALID.match(supplied) else uuid.uuid4().hex

    @app.after_request
    def echo_request_id(response):
        response.headers[HEADER] = g.get("request_id") or uuid.uuid4().hex
        return response
