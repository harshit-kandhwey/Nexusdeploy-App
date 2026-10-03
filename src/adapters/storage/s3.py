import boto3
from botocore.exceptions import BotoCoreError, ClientError

from ...services import circuit_breaker
from .base import StorageBackend, StorageError


class S3StorageBackend(StorageBackend):
    """S3-compatible object storage: real AWS S3, or any service that speaks
    the S3 API (MinIO, Cloudflare R2, Ceph) via endpoint_url. No object ACL is
    set on upload: newer AWS buckets reject ACLs by default, and most
    S3-compatible services either ignore or reject them too — access is
    controlled by the bucket's own policy instead.

    This module (and boto3) is only ever imported when STORAGE_BACKEND=s3
    (see adapters/storage/__init__.py's factory), so a deployment that never
    selects it need not have boto3 importable."""

    def __init__(self, bucket, region, endpoint_url=None, circuit_breaker_threshold=5, circuit_breaker_open_seconds=60):
        self._bucket = bucket
        self._client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)
        self._cb_threshold = circuit_breaker_threshold
        self._cb_open_seconds = circuit_breaker_open_seconds

    def _guard(self):
        return circuit_breaker.guard("storage", StorageError, self._cb_threshold, self._cb_open_seconds)

    def upload(self, key, fileobj, content_type=None):
        extra_args = {"ContentType": content_type} if content_type else {}
        with self._guard():
            try:
                self._client.upload_fileobj(fileobj, self._bucket, key, ExtraArgs=extra_args)
            except (ClientError, BotoCoreError) as e:
                raise StorageError(str(e)) from e

    def download_url(self, key, expires_in=3600):
        # Presigning is local signing only: no network call, so it stays outside the breaker.
        # A success here must not clear the failure count of real S3 calls.
        try:
            return self._client.generate_presigned_url(
                "get_object", Params={"Bucket": self._bucket, "Key": key}, ExpiresIn=expires_in
            )
        except (ClientError, BotoCoreError) as e:
            raise StorageError(str(e)) from e

    def open(self, key):
        with self._guard():
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=key)
            except (ClientError, BotoCoreError) as e:
                raise StorageError(str(e)) from e
            return response["Body"]

    def delete(self, key):
        with self._guard():
            try:
                self._client.delete_object(Bucket=self._bucket, Key=key)
            except (ClientError, BotoCoreError) as e:
                raise StorageError(str(e)) from e

    def exists(self, key):
        with self._guard():
            try:
                self._client.head_object(Bucket=self._bucket, Key=key)
                return True
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                    return False
                raise StorageError(str(e)) from e
            except BotoCoreError as e:
                raise StorageError(str(e)) from e
