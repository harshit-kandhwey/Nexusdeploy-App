import re
from abc import ABC, abstractmethod
from urllib.parse import quote

# A presigned download link is a bearer credential: whoever holds it can fetch the file until it expires.
# Five minutes is long enough to follow the redirect and short enough that a leaked link (a log, a
# browser history) is soon useless.
PRESIGN_SECONDS = 300


_HEADER_UNSAFE = re.compile(r"[\x00-\x1f\x7f]")
_FALLBACK_UNSAFE = re.compile(r'[^\x20-\x7e]|["\\%/]')


def attachment_content_disposition(filename):
    """
    A Content-Disposition value (RFC 6266) that makes a browser save the object under `filename`.

    The name is the client's own, so every control character (CR and LF included) is dropped before it goes into a
    header. `filename` is an ASCII fallback with the quote, backslash, percent and slash replaced; `filename*` carries
    the full name as UTF-8, percent-encoded.
    """
    name = _HEADER_UNSAFE.sub("", filename or "") or "download"
    fallback = _FALLBACK_UNSAFE.sub("_", name)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


class StorageError(Exception):
    """A storage operation failed."""


class StorageBackend(ABC):
    """Object storage: one blob per key. Every method may raise StorageError."""

    @abstractmethod
    def upload(self, key, fileobj, content_type=None):
        """Store fileobj's contents under key, overwriting any existing object there."""

    @abstractmethod
    def download_url(self, key, expires_in=PRESIGN_SECONDS, filename=None):
        """A URL the caller can GET key from directly, or None if the backend has
        no such thing — the caller then streams the object itself via open().
        `filename`, when given, is the name the download should be saved under (as an attachment);
        a backend that serves the bytes itself ignores it."""

    @abstractmethod
    def open(self, key):
        """A readable binary file-like object for key. Caller closes it."""

    @abstractmethod
    def delete(self, key):
        """Remove key. Deleting a key that does not exist is not an error."""

    @abstractmethod
    def exists(self, key):
        """Whether key currently has an object stored under it."""
