"""A subject or recipient with a line break must not reach the mail headers, and must not escape the adapter as
a bare ValueError: the callers catch EmailError, so anything else was an unhandled error in the task."""

from unittest.mock import MagicMock, patch

import pytest

from src.adapters.email.base import EmailError
from src.adapters.email.smtp import SMTPEmailBackend


def _backend(from_addr="app@example.test"):
    return SMTPEmailBackend(host="mail.example.test", port=25, from_addr=from_addr)


def _send(backend, to, subject):
    client = MagicMock()
    smtp_class = MagicMock()
    smtp_class.return_value.__enter__.return_value = client
    with patch("src.adapters.email.smtp.smtplib.SMTP", smtp_class):
        backend.send(to, subject, "body")
    return client, smtp_class


@pytest.mark.parametrize("title", ["Fix login\r\nBcc: attacker@example.test", "two\nlines", "tab\there", "nul\x00byte"])
def test_a_subject_with_line_breaks_goes_out_on_one_line(title):
    client, _ = _send(_backend(), "b@example.test", title)

    message = client.send_message.call_args.args[0]
    subject = message["Subject"]
    assert "\n" not in subject and "\r" not in subject and "\x00" not in subject
    assert message["Bcc"] is None  # nothing smuggled in as a header


@pytest.mark.parametrize(
    "to", ["b@example.test\r\nBcc: attacker@example.test", "b@example.test\n", "b\x00@example.test"]
)
def test_a_recipient_with_a_control_character_is_refused_not_cleaned(to):
    smtp_class = MagicMock()
    with patch("src.adapters.email.smtp.smtplib.SMTP", smtp_class):
        with pytest.raises(EmailError, match="control character"):
            _backend().send(to, "subject", "body")

    smtp_class.assert_not_called()  # nothing was sent, and no connection was opened


def test_any_other_header_the_email_package_refuses_is_an_email_error():
    smtp_class = MagicMock()
    with patch("src.adapters.email.smtp.smtplib.SMTP", smtp_class):
        with pytest.raises(EmailError, match="message refused"):
            _backend(from_addr="app@example.test\nBcc: x@example.test").send("b@example.test", "s", "b")

    smtp_class.assert_not_called()


def test_a_normal_message_is_unchanged():
    client, _ = _send(_backend(), "b@example.test", "Task assigned: Write docs")

    message = client.send_message.call_args.args[0]
    assert message["Subject"] == "Task assigned: Write docs" and message["To"] == "b@example.test"
