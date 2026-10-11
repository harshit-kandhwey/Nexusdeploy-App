import shutil
from pathlib import Path

from .base import StorageBackend, StorageError


class LocalStorageBackend(StorageBackend):
    """Stores objects as files under a root directory. No presigned URLs — the
    caller streams the object itself via open(). Zero extra infrastructure:
    the default for local development and for a deployment with no object
    storage configured."""

    def __init__(self, root):
        self._root = Path(root)

    def _path(self, key):
        # Resolve and check containment so a key like "../../etc/passwd" cannot escape root.
        try:
            path = (self._root / key).resolve()
        except ValueError as e:  # an embedded NUL byte
            raise StorageError(f"invalid key: {key!r}") from e
        root = self._root.resolve()
        if path != root and root not in path.parents:
            raise StorageError(f"key escapes the storage root: {key!r}")
        return path

    def upload(self, key, fileobj, content_type=None):
        path = self._path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "wb") as out:
                shutil.copyfileobj(fileobj, out)
        except OSError as e:
            raise StorageError(str(e)) from e

    def download_url(self, key, expires_in=3600, filename=None):
        return None

    def open(self, key):
        try:
            return open(self._path(key), "rb")
        except OSError as e:
            raise StorageError(str(e)) from e

    def delete(self, key):
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as e:
            raise StorageError(str(e)) from e

    def exists(self, key):
        return self._path(key).is_file()
