import logging

from .base import EmailBackend

logger = logging.getLogger(__name__)


class ConsoleEmailBackend(EmailBackend):
    """Logs the email instead of sending it. Zero infrastructure: the default
    for local development and for a deployment with no mail server configured.

    The body is not logged unless show_body is set: account emails carry live tokens."""

    def __init__(self, show_body=False):
        self._show_body = show_body

    def send(self, to, subject, body):
        if self._show_body:
            logger.info("EMAIL to=%s subject=%r body=%r", to, subject, body)
        else:
            logger.info(
                "EMAIL to=%s subject=%r body_length=%d (set CONSOLE_EMAIL_SHOW_BODY=true to log the body)",
                to,
                subject,
                len(body),
            )
