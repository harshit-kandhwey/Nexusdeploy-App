"""Remove stored objects whose database rows are already gone, and retry the removals that failed."""

from datetime import timedelta

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..adapters.storage import StorageError, get_storage_backend
from ..extensions import db
from ..models.pending_deletion import PendingDeletion
from ..models.types import utcnow

# A failed removal is retried at the next beat run, then after 30 minutes, an hour and so on, never more than 12
# hours apart; after MAX_ATTEMPTS the record stays for an operator (and is logged on every run).
MAX_ATTEMPTS = 12
BATCH_SIZE = 200
# How long a run's claim on a row lasts: a run that dies mid-batch leaves its rows due again after this.
CLAIM_SECONDS = 600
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
    # Each key is inserted inside its own savepoint, so a key another delete recorded first (the unique index
    # refuses it) loses only itself: the other keys of the batch, and the caller's own pending changes with
    # commit=False, stay in the transaction.
    if not commit:
        # The caller's pending changes are flushed here, outside the per-key handling below: a failure of
        # those must reach the caller, not be taken for an already-recorded key.
        db.session.flush()
    # SQLite's driver does not BEGIN before a SAVEPOINT, so the savepoint's release would commit the row on
    # its own and the caller could not roll it back; there (a test database, no concurrent writers) the
    # check below is enough.
    savepoints = db.session.get_bind().dialect.name != "sqlite"
    already = 0
    unrecorded = []
    for key, error in failed.items():
        try:
            if db.session.execute(select(PendingDeletion.id).where(PendingDeletion.storage_key == key)).first():
                already += 1
                continue
            row = PendingDeletion(
                storage_key=key, reason=reason[:100], last_error=type(error).__name__, next_attempt_at=utcnow()
            )
            if savepoints:
                with db.session.begin_nested():
                    db.session.add(row)
            else:
                db.session.add(row)
        except IntegrityError:
            already += 1
        except Exception:
            unrecorded.append(key)
            current_app.logger.exception("%s: object key %r could not be recorded for retry", reason, key)
    if already:
        current_app.logger.info("%s: %d object key(s) were already recorded for retry", reason, already)
    if not commit:
        return
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        current_app.logger.info("%s: %d object key(s) were already recorded for retry", reason, len(failed))
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "%s: %d object key(s) could not be recorded for retry: %r", reason, len(failed), list(failed)
        )


def retry_pending():
    """
    Try each due record once (at most BATCH_SIZE per run). Returns (removed, still_failing, gave_up): a record
    whose object is gone (a delete of a missing key is not an error) is dropped; one that fails again waits
    longer; one past MAX_ATTEMPTS is left in place and named in the log.

    The run claims its rows in one short transaction (their next_attempt_at is pushed out by CLAIM_SECONDS),
    calls storage with no transaction open, then records each outcome in a second short one. A storage outage
    therefore holds no row lock and no connection for the minutes the calls take, and a run that dies midway
    leaves its rows to come due again when the lease ends.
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
    claimed = [(row.id, row.storage_key) for row in due]
    for row in due:
        row.next_attempt_at = now + timedelta(seconds=CLAIM_SECONDS)
    db.session.commit()  # releases the row locks: the lease is what keeps another run away from these rows

    outcomes = []  # (id, None) when the object is gone, (id, error) when storage failed
    for row_id, key in claimed:
        try:
            get_storage_backend().delete(key)
        except StorageError as e:
            outcomes.append((row_id, e))
        else:
            outcomes.append((row_id, None))

    removed = still_failing = 0
    finished = utcnow()
    rows_by_id = {row.id: row for row in PendingDeletion.query.filter(PendingDeletion.id.in_([i for i, _ in claimed]))}
    for row_id, error in outcomes:
        row = rows_by_id.get(row_id)
        if row is None:  # removed by someone else since the claim
            continue
        if error is None:
            db.session.delete(row)
            removed += 1
            continue
        row.attempts += 1
        row.last_error = type(error).__name__
        row.next_attempt_at = finished + _delay(row.attempts)
        still_failing += 1
        if row.attempts >= MAX_ATTEMPTS:
            current_app.logger.error(
                "pending deletion %r (%s) failed %d times, giving up: remove the object by hand: %s",
                row.storage_key,
                row.reason,
                row.attempts,
                error,
            )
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
