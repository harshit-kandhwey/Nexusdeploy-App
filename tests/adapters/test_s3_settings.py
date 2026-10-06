"""S3 adapter settings: a presigned download link lives five minutes by default, and uploads can ask S3 for
server-side encryption (opt-in, because an S3-compatible service may refuse the header)."""

import io
from unittest.mock import MagicMock, patch

import pytest

from src.adapters.storage import _build
from src.adapters.storage.s3 import S3StorageBackend


def _backend(**kwargs):
    with patch("src.adapters.storage.s3.boto3") as boto3:
        boto3.client.return_value = MagicMock()
        backend = S3StorageBackend(bucket="b", region="us-east-1", **kwargs)
    return backend, backend._client


def _extra_args(client):
    return client.upload_fileobj.call_args.kwargs["ExtraArgs"]


def test_a_download_link_lasts_five_minutes_by_default():
    backend, client = _backend()

    backend.download_url("k")

    assert client.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 300


def test_a_caller_may_still_ask_for_another_lifetime():
    backend, client = _backend()

    backend.download_url("k", expires_in=60)

    assert client.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 60


def test_no_encryption_header_unless_configured():
    backend, client = _backend()

    backend.upload("k", io.BytesIO(b"x"), content_type="text/plain")

    assert _extra_args(client) == {"ContentType": "text/plain"}


def test_sse_s3_is_sent_when_configured():
    backend, client = _backend(server_side_encryption="AES256", kms_key_id="ignored-for-aes")

    backend.upload("k", io.BytesIO(b"x"))

    assert _extra_args(client) == {"ServerSideEncryption": "AES256"}


def test_sse_kms_sends_the_key_id():
    backend, client = _backend(server_side_encryption="aws:kms", kms_key_id="arn:aws:kms:eu-west-1:1:key/abc")

    backend.upload("k", io.BytesIO(b"x"), content_type="application/pdf")

    assert _extra_args(client) == {
        "ContentType": "application/pdf",
        "ServerSideEncryption": "aws:kms",
        "SSEKMSKeyId": "arn:aws:kms:eu-west-1:1:key/abc",
    }


def test_an_unknown_encryption_mode_is_refused_at_startup():
    with patch("src.adapters.storage.s3.boto3"):
        with pytest.raises(ValueError, match="STORAGE_S3_SSE"):
            S3StorageBackend(bucket="b", region="us-east-1", server_side_encryption="rot13")


def test_the_factory_passes_the_settings_through(app):
    app.config.update(
        STORAGE_BACKEND="s3", STORAGE_S3_BUCKET="b", STORAGE_S3_REGION="us-east-1", STORAGE_S3_SSE="AES256"
    )
    with patch("src.adapters.storage.s3.boto3"):
        backend = _build(app)

    assert backend._sse == "AES256"
