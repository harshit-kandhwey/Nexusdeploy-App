import smtplib
import ssl
from email.message import EmailMessage

from ...services import circuit_breaker
from .base import EmailBackend, EmailError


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
        message["From"] = self._from_addr
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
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
