from abc import ABC, abstractmethod
from dataclasses import dataclass


class ScanError(Exception):
    """The scan itself failed (backend unreachable, protocol error). Distinct
    from a scan that ran and found the file infected — that's a clean ScanResult."""


@dataclass(frozen=True)
class ScanResult:
    clean: bool
    signature: str | None = None


class ScanBackend(ABC):
    """Malware scanning. scan() may raise ScanError; a completed scan never
    raises even when the file is infected — that's ScanResult(clean=False, ...)."""

    @abstractmethod
    def scan(self, fileobj):
        """Scan fileobj (a readable binary stream) and return a ScanResult."""
