import boto3
from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import BotoCoreError, ClientError

from ...services import circuit_breaker
from .base import PRESIGN_SECONDS, StorageBackend, StorageError, attachment_content_disposition

# Throttling answers mean the service is overloaded, so they count toward the breaker like a 5xx.
_THROTTLING_CODES = {"SlowDown", "Throttling", "ThrottlingException", "RequestLimitExceeded"}

# Server-side encryption modes S3 accepts on upload. Opt-in: S3-compatible services may refuse the header,
# and AWS encrypts new objects with SSE-S3 by default anyway; set STORAGE_S3_SSE to require a specific mode.
_SSE_MODES = ("AES256", "aws:kms", "aws:kms:dsse")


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

    def __init__(
        self,
        bucket,
        region,
        endpoint_url=None,
        circuit_breaker_threshold=5,
        circuit_breaker_open_seconds=60,
        server_side_encryption=None,
        kms_key_id=None,
    ):
        if server_side_encryption is not None and server_side_encryption not in _SSE_MODES:
            raise ValueError(f"STORAGE_S3_SSE must be one of {', '.join(_SSE_MODES)}, got {server_side_encryption!r}")
        self._sse = server_side_encryption
        self._kms_key_id = kms_key_id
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
        if self._sse:
            extra_args["ServerSideEncryption"] = self._sse
            if self._kms_key_id and self._sse.startswith("aws:kms"):
                extra_args["SSEKMSKeyId"] = self._kms_key_id
        self._call(lambda: self._client.upload_fileobj(fileobj, self._bucket, key, ExtraArgs=extra_args))

    def download_url(self, key, expires_in=PRESIGN_SECONDS, filename=None):
        # Presigning is local signing only: no network call, so it stays outside the breaker.
        # A success here must not clear the failure count of real S3 calls.
        params = {"Bucket": self._bucket, "Key": key}
        if filename is not None:
            # Without it a PDF or an image renders inline on the storage origin.
            params["ResponseContentDisposition"] = attachment_content_disposition(filename)
        try:
            return self._client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires_in)
        except (ClientError, BotoCoreError) as e:
            raise StorageError(str(e)) from e

    def open(self, key):
        response = self._call(lambda: self._client.get_object(Bucket=self._bucket, Key=key))
        return response["Body"]

    def delete(self, key):
        self._call(lambda: self._client.delete_object(Bucket=self._bucket, Key=key))

    def exists(self, key):
        """
        Whether key has an object. The credentials need s3:ListBucket on the bucket: without it S3 answers a HEAD
        for a missing key with 403, not 404, and this raises StorageError instead of returning False.
        """

        def head():
            try:
                self._client.head_object(Bucket=self._bucket, Key=key)
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                    return False
                raise
            return True

        return self._call(head)
