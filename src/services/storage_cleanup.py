"""Remove stored objects whose database rows are already gone."""

from flask import current_app

from ..adapters.storage import StorageError, get_storage_backend


def remove_objects(keys, reason):
    """
    Delete each key from object storage, after the transaction that dropped its row has committed. A
    failure is logged and skipped, never raised: the row is gone, so the caller's delete is final and
    all that is left is an unreferenced object. Returns the keys that could not be removed.
    """
    failed = []
    for key in keys:
        try:
            get_storage_backend().delete(key)
        except StorageError as e:
            failed.append(key)
            current_app.logger.error("%s: object %r was not removed: %s", reason, key, e)
    return failed
