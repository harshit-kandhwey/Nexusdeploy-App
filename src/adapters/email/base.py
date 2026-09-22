from abc import ABC, abstractmethod


class EmailError(Exception):
    """An email failed to send."""


class EmailBackend(ABC):
    """Outbound email. send() may raise EmailError on failure."""

    @abstractmethod
    def send(self, to, subject, body):
        """Send a plain-text email to a single address."""
