import re
import smtplib
import ssl
from email.message import EmailMessage

from ...services import circuit_breaker
from .base import EmailBackend, EmailError

_LINE_BREAKS = re.compile("[\x00-\x1f\x7f]+")


def _one_line(subject):
    """A subject on one line: a title with a newline (or any control character) becomes a space."""
    return _LINE_BREAKS.sub(" ", subject).strip()


def _address(to):
    """The recipient exactly as given, or EmailError. A line break in an address is an injection attempt,
    and rewriting a recipient could send the message to someone else, so it is refused, not cleaned."""
    if _LINE_BREAKS.search(to):
        raise EmailError("recipient contains a control character")
    return to


class MessageRejected(Exception):
    """The server refused this one message. It answered, so this is not an outage and must not trip the breaker."""


class SMTPEmailBackend(EmailBackend):
    """Sends over SMTP. Works against a real mail server or a local dev
    catcher (MailHog, Mailpit) with use_tls=False and no credentials."""

    def __init__(
        self,
        host,
        port,
        from_addr,
        username=None,
        password=None,
        use_tls=False,
        circuit_breaker_threshold=5,
        circuit_breaker_open_seconds=60,
    ):
        self._host = host
        self._port = port
        self._from_addr = from_addr
        self._username = username
        self._password = password
        self._use_tls = use_tls
        self._cb_threshold = circuit_breaker_threshold
        self._cb_open_seconds = circuit_breaker_open_seconds

    def send(self, to, subject, body):
        message = EmailMessage()
        try:
            message["From"] = self._from_addr
            message["To"] = _address(to)
            message["Subject"] = _one_line(subject)
            message.set_content(body)
        except ValueError as e:
            # Whatever else the email package refuses to put in a header: a failed send, not an unhandled
            # exception in the caller (notify and the account emails catch EmailError and log it).
            raise EmailError(f"message refused: {e}") from e
        try:
            with circuit_breaker.guard("email", EmailError, self._cb_threshold, self._cb_open_seconds):
                try:
                    with smtplib.SMTP(self._host, self._port, timeout=10) as client:
                        if self._use_tls:
                            # Verified context: the default starttls() context skips the cert and hostname checks.
                            client.starttls(context=ssl.create_default_context())
                        if self._username:
                            client.login(self._username, self._password)
                        client.send_message(message)
                except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as e:
                    raise MessageRejected(str(e)) from e
                except (smtplib.SMTPException, OSError) as e:
                    raise EmailError(str(e)) from e
        except MessageRejected as e:
            raise EmailError(str(e)) from e
