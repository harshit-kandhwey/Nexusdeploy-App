"""
Circuit-breaker wiring on the two network adapters. src/services/circuit_breaker.py's own
behaviour (threshold, TTL, fail-open on a Redis error, exception-type discrimination) is
covered by tests/runtime/test_circuit_breaker.py; these tests prove each adapter actually
calls guard() around its network call, so that once the breaker trips, the underlying
boto3/smtplib call is skipped entirely rather than attempted and then failing again.

Redis is mocked directly (like test_circuit_breaker.py), not routed through the real test
Redis via the `app` fixture, so these stay deterministic regardless of what other tests or a
previous run left in the shared test Redis (see repo-environment-traps memory).
"""

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from src.adapters.email.base import EmailError
from src.adapters.email.smtp import SMTPEmailBackend
from src.adapters.storage.base import StorageError
from src.adapters.storage.s3 import S3StorageBackend


def _client_error():
    return ClientError({"Error": {"Code": "500", "Message": "boom"}}, "PutObject")


def test_s3_breaker_opens_after_threshold_and_skips_the_boto_call():
    with (
        patch("src.adapters.storage.s3.boto3.client") as mock_boto_client,
        patch("src.extensions.redis_client") as mock_redis,
    ):
        mock_client = MagicMock()
        mock_client.upload_fileobj.side_effect = _client_error()
        mock_boto_client.return_value = mock_client
        mock_redis.exists.side_effect = [0, 0, 1]  # closed for the two real attempts, then open

        backend = S3StorageBackend("bucket", "us-east-1", circuit_breaker_threshold=2, circuit_breaker_open_seconds=60)

        for _ in range(2):
            with pytest.raises(StorageError):
                backend.upload("k", b"data")
        assert mock_client.upload_fileobj.call_count == 2

        with pytest.raises(StorageError, match="circuit"):
            backend.upload("k", b"data")
        assert mock_client.upload_fileobj.call_count == 2  # third call skipped by the breaker


def test_s3_breaker_state_is_shared_across_methods():
    """upload/download_url/open/delete/exists all guard the same "storage" breaker name —
    a failure from one method must be able to skip a call on a different method."""
    with (
        patch("src.adapters.storage.s3.boto3.client") as mock_boto_client,
        patch("src.extensions.redis_client") as mock_redis,
    ):
        mock_client = MagicMock()
        mock_client.upload_fileobj.side_effect = _client_error()
        mock_boto_client.return_value = mock_client
        mock_redis.exists.side_effect = [0, 1]  # the upload trips it; the delete finds it open

        backend = S3StorageBackend("bucket", "us-east-1", circuit_breaker_threshold=1, circuit_breaker_open_seconds=60)

        with pytest.raises(StorageError):
            backend.upload("k", b"data")

        with pytest.raises(StorageError, match="circuit"):
            backend.delete("k")
        mock_client.delete_object.assert_not_called()


def test_smtp_breaker_opens_after_threshold_and_skips_the_smtp_call():
    with (
        patch("src.adapters.email.smtp.smtplib.SMTP") as mock_smtp_cls,
        patch("src.extensions.redis_client") as mock_redis,
    ):
        mock_smtp_cls.side_effect = OSError("connection refused")
        mock_redis.exists.side_effect = [0, 0, 1]

        backend = SMTPEmailBackend(
            "host", 25, "from@example.com", circuit_breaker_threshold=2, circuit_breaker_open_seconds=60
        )

        for _ in range(2):
            with pytest.raises(EmailError):
                backend.send("to@example.com", "subject", "body")
        assert mock_smtp_cls.call_count == 2

        with pytest.raises(EmailError, match="circuit"):
            backend.send("to@example.com", "subject", "body")
        assert mock_smtp_cls.call_count == 2  # third call skipped by the breaker
