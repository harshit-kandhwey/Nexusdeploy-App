"""S3 adapter: every botocore failure becomes StorageError, so the breaker and callers see it."""

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from src.adapters.storage.base import StorageError
from src.adapters.storage.s3 import S3StorageBackend


@pytest.fixture
def backend():
    with patch("src.adapters.storage.s3.boto3") as boto3:
        boto3.client.return_value = MagicMock()
        yield S3StorageBackend(bucket="b", region="us-east-1")


def test_a_connection_failure_on_upload_is_a_storage_error(backend):
    # Regression: only ClientError was caught, so a network failure escaped as a raw botocore error.
    backend._client.upload_fileobj.side_effect = EndpointConnectionError(endpoint_url="http://s3")
    with pytest.raises(StorageError):
        backend.upload("k", object())


def test_a_connection_failure_on_delete_is_a_storage_error(backend):
    backend._client.delete_object.side_effect = EndpointConnectionError(endpoint_url="http://s3")
    with pytest.raises(StorageError):
        backend.delete("k")


def test_a_connection_failure_on_exists_is_a_storage_error(backend):
    backend._client.head_object.side_effect = EndpointConnectionError(endpoint_url="http://s3")
    with pytest.raises(StorageError):
        backend.exists("k")


def _client_error(code, status):
    return ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "GetObject")


def test_a_missing_key_is_a_storage_error_but_does_not_count_toward_the_breaker(backend):
    # Regression: NoSuchKey is a healthy answer; counting it let a few missing attachments open the breaker.
    backend._client.get_object.side_effect = _client_error("NoSuchKey", 404)
    with patch("src.services.circuit_breaker.record_failure") as record_failure:
        with pytest.raises(StorageError):
            backend.open("missing")

    record_failure.assert_not_called()


def test_a_server_error_counts_toward_the_breaker(backend):
    backend._client.delete_object.side_effect = _client_error("InternalError", 500)
    with patch("src.services.circuit_breaker.record_failure") as record_failure:
        with pytest.raises(StorageError):
            backend.delete("k")

    record_failure.assert_called_once()


def test_throttling_counts_toward_the_breaker(backend):
    backend._client.delete_object.side_effect = _client_error("SlowDown", 503)
    with patch("src.services.circuit_breaker.record_failure") as record_failure:
        with pytest.raises(StorageError):
            backend.delete("k")

    record_failure.assert_called_once()
