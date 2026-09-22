"""Malware-scan adapter: selects an implementation of ScanBackend by
SCAN_BACKEND (none default -- reports every file clean -- or clamav)."""

from flask import current_app

from .base import ScanBackend, ScanError, ScanResult

__all__ = ["ScanBackend", "ScanError", "ScanResult", "get_scan_backend"]


def get_scan_backend(app=None):
    """The app's ScanBackend, built once per app and cached on app.extensions."""
    app = app or current_app._get_current_object()
    if "scan_backend" not in app.extensions:
        app.extensions["scan_backend"] = _build(app)
    return app.extensions["scan_backend"]


def _build(app):
    backend = app.config["SCAN_BACKEND"]
    if backend == "none":
        from .noop import NoOpScanBackend

        return NoOpScanBackend()
    if backend == "clamav":
        from .clamav import ClamAVScanBackend

        return ClamAVScanBackend(host=app.config["CLAMAV_HOST"], port=app.config["CLAMAV_PORT"])
    raise ValueError(f"Unknown SCAN_BACKEND: {backend!r}")
