from .base import ScanBackend, ScanResult


class NoOpScanBackend(ScanBackend):
    """No scanning happens; every file is reported clean. The default so a
    deployment with no scanner configured still has a working upload flow.
    Appropriate for local development only — a real deployment should set
    SCAN_BACKEND=clamav."""

    def scan(self, fileobj):
        return ScanResult(clean=True)
