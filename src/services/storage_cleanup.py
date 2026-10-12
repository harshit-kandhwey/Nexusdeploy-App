"""Remove stored objects whose database rows are already gone, and retry the removals that failed."""

from datetime import timedelta

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ..adapters.storage import StorageError, get_storage_backend
from ..extensions import db
from ..models.pending_deletion import PendingDeletion
from ..models.types import utcnow

# A failed removal is retried at the next beat run, then after 30 minutes, an hour and so on, never more than 12
# hours apart; after MAX_ATTEMPTS the record stays for an operator (and is logged on every run).
MAX_ATTEMPTS = 12
BATCH_SIZE = 200
FIRST_DELAY = timedelta(minutes=15)
MAX_DELAY = timedelta(hours=12)


def _delay(attempts):
    return min(FIRST_DELAY * 2 ** (attempts - 1), MAX_DELAY)


def remove_objects(keys, reason, commit=True):
    """
    Delete each key from object storage, after the transaction that dropped its row has committed. A
    failure is logged and recorded in pending_deletions for beat to retry, never raised: the row is gone,
    so the caller's delete is final and all that is left is an unreferenced object. Returns the keys that
    could not be removed.

    With commit=False the records are only added to the session, for a caller that commits its own changes
    next (so a record and the change that caused it are saved together).
    """
    failed = {}
    for key in keys:
        try:
            get_storage_backend().delete(key)
        except StorageError as e:
            failed[key] = e
            current_app.logger.error("%s: object %r was not removed: %s", reason, key, e)
    if failed:
        _record(failed, reason, commit)
    return list(failed)


def _record(failed, reason, commit):
    if not commit:
        _add(failed, reason)
        return
    try:
        _add(failed, reason)
        db.session.commit()
    except IntegrityError:
        # Another delete recorded the same key between the check in _add and this insert: it is recorded.
        db.session.rollback()
        current_app.logger.info("%s: %d object key(s) were already recorded for retry", reason, len(failed))
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "%s: %d object key(s) could not be recorded for retry: %r", reason, len(failed), list(failed)
        )


def _add(failed, reason):
    known = {
        key
        for (key,) in db.session.query(PendingDeletion.storage_key).filter(
            PendingDeletion.storage_key.in_(list(failed))
        )
    }
    for key, error in failed.items():
        if key not in known:
            db.session.add(
                PendingDeletion(
                    storage_key=key, reason=reason[:100], last_error=type(error).__name__, next_attempt_at=utcnow()
                )
            )


def retry_pending():
    """
    Try each due record once (at most BATCH_SIZE per run). Returns (removed, still_failing, gave_up): a record
    whose object is gone (a delete of a missing key is not an error) is dropped; one that fails again waits
    longer; one past MAX_ATTEMPTS is left in place and named in the log.
    """
    now = utcnow()
    due = (
        PendingDeletion.query.filter(PendingDeletion.attempts < MAX_ATTEMPTS, PendingDeletion.next_attempt_at <= now)
        .order_by(PendingDeletion.next_attempt_at, PendingDeletion.id)
        .limit(BATCH_SIZE)
        # Rows another overlapping run holds are skipped, so two runs split the work instead of deleting the same
        # objects twice or failing at commit. SQLAlchemy leaves the clause out on SQLite, which has no row locks.
        .with_for_update(skip_locked=True)
        .all()
    )
    removed = still_failing = 0
    for row in due:
        try:
            get_storage_backend().delete(row.storage_key)
        except StorageError as e:
            row.attempts += 1
            row.last_error = type(e).__name__
            row.next_attempt_at = now + _delay(row.attempts)
            still_failing += 1
            if row.attempts >= MAX_ATTEMPTS:
                current_app.logger.error(
                    "pending deletion %r (%s) failed %d times, giving up: remove the object by hand: %s",
                    row.storage_key,
                    row.reason,
                    row.attempts,
                    e,
                )
        else:
            db.session.delete(row)
            removed += 1
    db.session.commit()

    abandoned_query = PendingDeletion.query.filter(PendingDeletion.attempts >= MAX_ATTEMPTS)
    abandoned_count = abandoned_query.count()
    # A long outage can abandon many keys, and this runs on every beat: name a bounded sample, then the total.
    for row in abandoned_query.order_by(PendingDeletion.id).limit(BATCH_SIZE):
        current_app.logger.error(
            "pending deletion %r (%s) gave up after %d attempts (last error %s); remove the object by hand",
            row.storage_key,
            row.reason,
            row.attempts,
            row.last_error,
        )
    if abandoned_count > BATCH_SIZE:
        current_app.logger.error(
            "%d pending deletions in all have given up; the first %d are named above", abandoned_count, BATCH_SIZE
        )
    return removed, still_failing, abandoned_count
