import smtplib
from email.message import EmailMessage

from .base import EmailBackend, EmailError


class SMTPEmailBackend(EmailBackend):
    """Sends over SMTP. Works against a real mail server or a local dev
    catcher (MailHog, Mailpit) with use_tls=False and no credentials."""

    def __init__(self, host, port, from_addr, username=None, password=None, use_tls=False):
        self._host = host
        self._port = port
        self._from_addr = from_addr
        self._username = username
        self._password = password
        self._use_tls = use_tls

    def send(self, to, subject, body):
        message = EmailMessage()
        message["From"] = self._from_addr
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        try:
            with smtplib.SMTP(self._host, self._port, timeout=10) as client:
                if self._use_tls:
                    client.starttls()
                if self._username:
                    client.login(self._username, self._password)
                client.send_message(message)
        except (smtplib.SMTPException, OSError) as e:
            raise EmailError(str(e)) from e
