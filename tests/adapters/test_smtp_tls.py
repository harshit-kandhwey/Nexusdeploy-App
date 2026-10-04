"""STARTTLS must verify the server certificate and hostname. The default
starttls() context skips both checks, so the connection would be encrypted
to anyone who answers on the host."""

import ssl
from unittest.mock import MagicMock, patch

from src.adapters.email.smtp import SMTPEmailBackend


def test_starttls_uses_a_verified_context():
    client = MagicMock()
    smtp_class = MagicMock()
    smtp_class.return_value.__enter__.return_value = client
    backend = SMTPEmailBackend(host="mail.example.test", port=587, from_addr="a@example.test", use_tls=True)

    with patch("src.adapters.email.smtp.smtplib.SMTP", smtp_class):
        backend.send("b@example.test", "subject", "body")

    client.starttls.assert_called_once()
    context = client.starttls.call_args.kwargs.get("context")
    assert isinstance(context, ssl.SSLContext), "starttls() was called without a verified context"
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED
