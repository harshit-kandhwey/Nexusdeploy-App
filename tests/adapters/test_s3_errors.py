"""S3 adapter: every botocore failure becomes StorageError, so the breaker and callers see it."""

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import EndpointConnectionError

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
