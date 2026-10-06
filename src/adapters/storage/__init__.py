"""Object storage adapter: selects an implementation of StorageBackend by
STORAGE_BACKEND (local default, s3 for AWS S3 or an S3-compatible service)."""

from flask import current_app

from .base import StorageBackend, StorageError

__all__ = ["StorageBackend", "StorageError", "get_storage_backend"]


def get_storage_backend(app=None):
    """The app's StorageBackend, built once per app and cached on app.extensions."""
    app = app or current_app._get_current_object()
    if "storage_backend" not in app.extensions:
        app.extensions["storage_backend"] = _build(app)
    return app.extensions["storage_backend"]


def _build(app):
    backend = app.config["STORAGE_BACKEND"]
    if backend == "local":
        from .local import LocalStorageBackend

        return LocalStorageBackend(app.config["STORAGE_LOCAL_ROOT"])
    if backend == "s3":
        from .s3 import S3StorageBackend

        return S3StorageBackend(
            bucket=app.config["STORAGE_S3_BUCKET"],
            region=app.config["STORAGE_S3_REGION"],
            endpoint_url=app.config.get("S3_ENDPOINT_URL"),
            server_side_encryption=app.config.get("STORAGE_S3_SSE"),
            kms_key_id=app.config.get("STORAGE_S3_KMS_KEY_ID"),
            circuit_breaker_threshold=app.config["CIRCUIT_BREAKER_FAILURE_THRESHOLD"],
            circuit_breaker_open_seconds=app.config["CIRCUIT_BREAKER_OPEN_SECONDS"],
        )
    raise ValueError(f"Unknown STORAGE_BACKEND: {backend!r}")
