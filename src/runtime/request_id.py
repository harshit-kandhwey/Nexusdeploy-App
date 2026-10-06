"""
Per-request correlation ID: accepted or generated, echoed, logged and stored on audit rows. A task a request
queues keeps the ID, so its log lines and audit rows can be joined to that request.
"""

import contextvars
import logging
import re
import uuid

from flask import g, has_request_context, request

from .logs import TEXT_FORMAT as LOG_FORMAT  # noqa: F401  (re-exported: the text format lives beside the JSON one)

HEADER = "X-Request-ID"
# Only characters that are safe in a log line and a header; anything else is replaced,
# so a client cannot inject newlines or forge log fields through the ID.
# Used with fullmatch: "$" would also accept a trailing newline, which could forge a log line.
_VALID = re.compile(r"[A-Za-z0-9._-]{1,64}")

# The message header (and the attribute on the running task's request) that carries the ID to a worker.
TASK_HEADER = "request_id"

_factory_installed = False
_propagation_installed = False
# Set while a task runs in a worker. A context variable, not a Flask global: a worker has no request context.
_task_request_id = contextvars.ContextVar("task_request_id", default=None)


def current_request_id():
    """The ID of the active request, or of the request that queued the running task; None otherwise."""
    if has_request_context():
        return g.get("request_id")
    return _task_request_id.get()


def _install_task_propagation():
    """
    Send the request ID with every task published inside a request (or inside a task, so a retry keeps it), and
    make it the current ID while the task runs. It travels as a message header, not an argument, so no task
    signature changes.
    """
    global _propagation_installed
    if _propagation_installed:
        return
    from celery.signals import before_task_publish, task_postrun, task_prerun

    tokens = {}

    def carry(headers=None, **kwargs):
        request_id = current_request_id()
        if request_id and headers is not None:
            headers[TASK_HEADER] = request_id

    def adopt(task_id=None, task=None, **kwargs):
        supplied = getattr(task.request, TASK_HEADER, None) if task is not None else None
        # The same rule as for a client-supplied header: nothing that could forge a log field.
        valid = isinstance(supplied, str) and _VALID.fullmatch(supplied)
        tokens[task_id] = _task_request_id.set(supplied if valid else None)

    def release(task_id=None, **kwargs):
        token = tokens.pop(task_id, None)
        if token is not None:
            _task_request_id.reset(token)

    before_task_publish.connect(carry, weak=False)
    task_prerun.connect(adopt, weak=False)
    task_postrun.connect(release, weak=False)
    _propagation_installed = True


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
    _install_task_propagation()

    @app.before_request
    def assign_request_id():
        supplied = request.headers.get(HEADER, "")
        g.request_id = supplied if _VALID.fullmatch(supplied) else uuid.uuid4().hex

    @app.after_request
    def echo_request_id(response):
        response.headers[HEADER] = g.get("request_id") or uuid.uuid4().hex
        return response
