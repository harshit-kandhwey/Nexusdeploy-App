"""Shared behaviour every StorageBackend implementation must satisfy. Runs
against LocalStorageBackend always, and against S3StorageBackend when
STORAGE_S3_TEST_ENDPOINT points at a reachable S3-compatible service (MinIO
in CI; unset and skipped in an ordinary local run)."""

import io
import os

import pytest

from src.adapters.storage.base import StorageError
from src.adapters.storage.local import LocalStorageBackend


def _local_backend(tmp_path):
    return LocalStorageBackend(str(tmp_path / "storage"))


def _s3_backend():
    endpoint = os.environ.get("STORAGE_S3_TEST_ENDPOINT")
    if not endpoint:
        pytest.skip("STORAGE_S3_TEST_ENDPOINT not set; no S3-compatible service to test against")

    import boto3

    from src.adapters.storage.s3 import S3StorageBackend

    bucket = os.environ.get("STORAGE_S3_TEST_BUCKET", "nexusdeploy-test")
    client = boto3.client("s3", region_name="us-east-1", endpoint_url=endpoint)
    try:
        client.create_bucket(Bucket=bucket)
    except client.exceptions.BucketAlreadyOwnedByYou:
        pass
    except client.exceptions.BucketAlreadyExists:
        pass
    except Exception as e:  # pragma: no cover - only hit when MinIO is unreachable
        pytest.skip(f"cannot reach {endpoint}: {e}")
    return S3StorageBackend(bucket=bucket, region="us-east-1", endpoint_url=endpoint)


@pytest.fixture(params=["local", "s3"])
def backend(request, tmp_path):
    if request.param == "local":
        return _local_backend(tmp_path)
    return _s3_backend()


def test_upload_then_open_round_trips_the_content(backend):
    key = "docs/a.txt"
    backend.upload(key, io.BytesIO(b"hello world"), content_type="text/plain")

    with backend.open(key) as f:
        assert f.read() == b"hello world"


def test_exists_is_false_before_upload_and_true_after(backend):
    key = "docs/b.txt"
    assert backend.exists(key) is False

    backend.upload(key, io.BytesIO(b"x"))
    assert backend.exists(key) is True


def test_delete_removes_the_object(backend):
    key = "docs/c.txt"
    backend.upload(key, io.BytesIO(b"x"))

    backend.delete(key)
    assert backend.exists(key) is False


def test_delete_of_a_missing_key_is_not_an_error(backend):
    backend.delete("docs/never-uploaded.txt")


def test_upload_overwrites_an_existing_key(backend):
    key = "docs/d.txt"
    backend.upload(key, io.BytesIO(b"first"))
    backend.upload(key, io.BytesIO(b"second"))

    with backend.open(key) as f:
        assert f.read() == b"second"


def test_open_of_a_missing_key_raises_storage_error(backend):
    with pytest.raises(StorageError):
        backend.open("docs/never-uploaded.txt")


# ── local-only: no "root" concept exists for the other backends ─────────────


def test_local_backend_refuses_a_key_that_escapes_the_root(tmp_path):
    backend = _local_backend(tmp_path)

    with pytest.raises(StorageError):
        backend.upload("../escape.txt", io.BytesIO(b"x"))


def test_local_backend_has_no_download_url(tmp_path):
    backend = _local_backend(tmp_path)
    backend.upload("docs/e.txt", io.BytesIO(b"x"))

    assert backend.download_url("docs/e.txt") is None


def test_local_backend_refuses_a_key_with_a_nul_byte(tmp_path):
    backend = _local_backend(tmp_path)

    for call in (
        lambda: backend.upload("docs/a\x00b.txt", io.BytesIO(b"x")),
        lambda: backend.open("docs/a\x00b.txt"),
        lambda: backend.delete("docs/a\x00b.txt"),
        lambda: backend.exists("docs/a\x00b.txt"),
    ):
        with pytest.raises(StorageError):
            call()
