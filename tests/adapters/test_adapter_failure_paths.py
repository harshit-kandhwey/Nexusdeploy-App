"""Failure answers of the adapters that no test reached."""

import smtplib
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from src.adapters.email.base import EmailError
from src.adapters.email.smtp import SMTPEmailBackend
from src.adapters.scan.base import ScanError
from src.adapters.scan.clamav import ClamAVScanBackend
from src.adapters.storage.base import StorageError
from src.adapters.storage.local import LocalStorageBackend
from src.adapters.storage.s3 import S3StorageBackend


def _smtp(**kwargs):
    return SMTPEmailBackend("mail.example", 25, "from@example.com", **kwargs)


def test_smtp_logs_in_with_the_credentials_it_was_given():
    with patch("src.adapters.email.smtp.smtplib.SMTP") as smtp:
        client = smtp.return_value.__enter__.return_value
        _smtp(username="mailer", password="secret").send("to@example.com", "s", "b")
    client.login.assert_called_once_with("mailer", "secret")
    client.send_message.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        smtplib.SMTPRecipientsRefused({"to@example.com": (550, b"no")}),
        smtplib.SMTPDataError(554, b"rejected"),
    ],
)
def test_smtp_refusal_of_one_message_is_an_email_error_that_does_not_open_the_breaker(error):
    with (
        patch("src.adapters.email.smtp.smtplib.SMTP") as smtp,
        patch("src.services.circuit_breaker.record_failure") as record_failure,
    ):
        smtp.return_value.__enter__.return_value.send_message.side_effect = error
        with pytest.raises(EmailError):
            _smtp().send("to@example.com", "s", "b")
    record_failure.assert_not_called()


def test_an_unreachable_smtp_server_is_an_email_error_and_counts_toward_the_breaker():
    with (
        patch("src.adapters.email.smtp.smtplib.SMTP", side_effect=OSError("unreachable")),
        patch("src.services.circuit_breaker.record_failure") as record_failure,
    ):
        with pytest.raises(EmailError):
            _smtp().send("to@example.com", "s", "b")
    record_failure.assert_called_once()


def test_a_reply_that_is_not_a_clamd_verdict_is_a_scan_error():
    with pytest.raises(ScanError):
        ClamAVScanBackend("h", 3310)._parse("garbage")


def test_a_presign_failure_is_a_storage_error():
    with patch("src.adapters.storage.s3.boto3") as boto3:
        client = MagicMock()
        boto3.client.return_value = client
        client.generate_presigned_url.side_effect = ClientError({"Error": {"Code": "x"}}, "GetObject")
        backend = S3StorageBackend(bucket="b", region="us-east-1")
        with pytest.raises(StorageError):
            backend.download_url("k")


def test_a_local_write_that_cannot_happen_is_a_storage_error(tmp_path):
    (tmp_path / "blocker").write_text("a file where a directory is needed")
    backend = LocalStorageBackend(tmp_path)
    with pytest.raises(StorageError):
        backend.upload("blocker/inside.txt", MagicMock(read=lambda *a: b""))
