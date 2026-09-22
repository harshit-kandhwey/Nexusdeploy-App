import logging

from .base import EmailBackend

logger = logging.getLogger(__name__)


class ConsoleEmailBackend(EmailBackend):
    """Logs the email instead of sending it. Zero infrastructure: the default
    for local development and for a deployment with no mail server configured."""

    def send(self, to, subject, body):
        logger.info("EMAIL to=%s subject=%r body=%r", to, subject, body)
