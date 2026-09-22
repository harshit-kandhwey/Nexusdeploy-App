from abc import ABC, abstractmethod


class StorageError(Exception):
    """A storage operation failed."""


class StorageBackend(ABC):
    """Object storage: one blob per key. Every method may raise StorageError."""

    @abstractmethod
    def upload(self, key, fileobj, content_type=None):
        """Store fileobj's contents under key, overwriting any existing object there."""

    @abstractmethod
    def download_url(self, key, expires_in=3600):
        """A URL the caller can GET key from directly, or None if the backend has
        no such thing — the caller then streams the object itself via open()."""

    @abstractmethod
    def open(self, key):
        """A readable binary file-like object for key. Caller closes it."""

    @abstractmethod
    def delete(self, key):
        """Remove key. Deleting a key that does not exist is not an error."""

    @abstractmethod
    def exists(self, key):
        """Whether key currently has an object stored under it."""
