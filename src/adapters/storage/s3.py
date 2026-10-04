import boto3
from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError

from ...services import circuit_breaker
from .base import StorageBackend, StorageError

# Throttling answers mean the service is overloaded, so they count toward the breaker like a 5xx.
_THROTTLING_CODES = {"SlowDown", "Throttling", "ThrottlingException", "RequestLimitExceeded"}


class _ClientRefusal(Exception):
    """S3 answered deliberately (a missing key, a denied request). The service is healthy, so this
    must not count toward the breaker; it is converted to StorageError outside the guard."""

    def __init__(self, cause):
        super().__init__(str(cause))
        self.cause = cause


def _is_outage(error):
    if not isinstance(error, ClientError):
        return True  # no usable response from the service: connection, DNS, timeout, upload failure
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
    code = error.response.get("Error", {}).get("Code", "")
    return status >= 500 or status == 429 or code in _THROTTLING_CODES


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

    def _call(self, operation):
        """Run one S3 call under the breaker. Outage-type failures count toward it; refusals do not."""
        try:
            with self._guard():
                try:
                    return operation()
                except (ClientError, BotoCoreError, S3UploadFailedError) as e:
                    if _is_outage(e):
                        raise StorageError(str(e)) from e
                    raise _ClientRefusal(e) from e
        except _ClientRefusal as e:
            raise StorageError(str(e.cause)) from e

    def upload(self, key, fileobj, content_type=None):
        extra_args = {"ContentType": content_type} if content_type else {}
        self._call(lambda: self._client.upload_fileobj(fileobj, self._bucket, key, ExtraArgs=extra_args))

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
        response = self._call(lambda: self._client.get_object(Bucket=self._bucket, Key=key))
        return response["Body"]

    def delete(self, key):
        self._call(lambda: self._client.delete_object(Bucket=self._bucket, Key=key))

    def exists(self, key):
        def head():
            try:
                self._client.head_object(Bucket=self._bucket, Key=key)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                    return False
                raise
            return True

        return self._call(head)
