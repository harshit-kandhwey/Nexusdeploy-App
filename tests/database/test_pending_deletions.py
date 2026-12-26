"""A stored object that could not be removed is recorded and retried by beat, not just logged.

Deleting an attachment, a task (its attachments) or an infected upload removes the database row first and the
stored object after. When the storage backend fails at that moment the row is gone for good, so without a record
the object would stay forever. Each such key goes into `pending_deletions`; `tasks.retry_pending_deletions` tries
again with a growing delay and, after PENDING_DELETION_MAX_ATTEMPTS, leaves the row for an operator and says so.
"""

import io
import logging
import os
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

from src.adapters.scan.base import ScanResult
from src.adapters.storage import get_storage_backend
from src.adapters.storage.base import StorageError
from src.extensions import celery, db
from src.models.attachment import Attachment
from src.models.audit_log import AuditLog
from src.models.pending_deletion import PendingDeletion
from src.models.project import Project
from src.models.task import Task
from src.models.types import utcnow
from src.models.user import User
from src.services import storage_cleanup
from src.services.storage_cleanup import remove_objects
from src.tasks.scan_tasks import scan_attachment
from src.tasks.scheduled_tasks import retry_pending_deletions


def failing_storage(message="endpoint https://s3.internal unreachable"):
    backend = MagicMock()
    backend.delete.side_effect = StorageError(message)
    return patch("src.services.storage_cleanup.get_storage_backend", return_value=backend)


def rows():
    return PendingDeletion.query.order_by(PendingDeletion.id).all()


# ── remove_objects ────────────────────────────────────────────────────────────────────────────────────


def test_a_removed_object_leaves_no_record(app):
    with app.app_context():
        backend = get_storage_backend()
        backend.upload("k/one", io.BytesIO(b"x"))
        assert remove_objects(["k/one"], "test") == []
        assert backend.exists("k/one") is False
        assert rows() == []


def test_a_failed_removal_is_recorded_with_the_error_class_only(app):
    with app.app_context(), failing_storage():
        assert remove_objects(["k/one", "k/two"], "task 7 deleted") == ["k/one", "k/two"]
        recorded = rows()
        assert [r.storage_key for r in recorded] == ["k/one", "k/two"]
        first = recorded[0]
        assert first.reason == "task 7 deleted" and first.attempts == 0
        assert first.last_error == "StorageError"
        assert "s3.internal" not in repr([(r.reason, r.last_error) for r in recorded])  # the message can name hosts
        assert first.next_attempt_at <= utcnow() and first.created_at is not None


def test_the_failure_is_still_logged_with_the_key_and_the_reason(app, caplog):
    with app.app_context(), failing_storage(), caplog.at_level(logging.ERROR):
        remove_objects(["k/one"], "attachment 3 deleted")
    assert "k/one" in caplog.text and "attachment 3 deleted" in caplog.text and "was not removed" in caplog.text


def test_a_key_that_is_already_pending_is_not_recorded_twice(app):
    with app.app_context(), failing_storage():
        remove_objects(["k/one"], "first")
        remove_objects(["k/one"], "second")
        assert [(r.storage_key, r.reason) for r in rows()] == [("k/one", "first")]


def test_a_failure_to_record_is_logged_and_never_raised(app, caplog):
    with app.app_context(), failing_storage(), caplog.at_level(logging.ERROR):
        with patch.object(db.session, "commit", side_effect=RuntimeError("database down")):
            assert remove_objects(["k/one"], "test") == ["k/one"]
    assert "k/one" in caplog.text and "could not be recorded" in caplog.text


def test_the_caller_can_commit_the_record_with_its_own_changes(app):
    with app.app_context(), failing_storage():
        remove_objects(["k/one"], "test", commit=False)
        db.session.rollback()
        assert rows() == []
        remove_objects(["k/one"], "test", commit=False)
        db.session.commit()
        assert len(rows()) == 1


# ── the places that delete ────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def task_with_attachments(app, auth_headers):
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        project = Project(name="P", team_id=user.team_id)
        db.session.add(project)
        db.session.flush()
        task = Task(title="T", project_id=project.id, creator_id=user.id)
        db.session.add(task)
        db.session.flush()
        ids = []
        for name in ("a", "b"):
            attachment = Attachment(
                filename=f"{name}.pdf", storage_key=f"attachments/{name}", task_id=task.id, uploaded_by=user.id
            )
            db.session.add(attachment)
            db.session.flush()
            ids.append(attachment.id)
        db.session.commit()
        return task.id, ids


def test_deleting_a_task_whose_objects_cannot_be_removed_records_every_key(
    app, client, manager_headers, task_with_attachments
):
    task_id, _ = task_with_attachments
    with failing_storage():
        r = client.delete(f"/api/v1/tasks/{task_id}", headers=manager_headers)
    assert r.status_code == 200
    with app.app_context():
        assert sorted(x.storage_key for x in rows()) == ["attachments/a", "attachments/b"]
        assert all(x.reason == f"task {task_id} deleted" for x in rows())


def test_deleting_an_attachment_whose_object_cannot_be_removed_records_the_key(
    app, client, manager_headers, task_with_attachments
):
    _, ids = task_with_attachments
    with failing_storage():
        r = client.delete(f"/api/v1/attachments/{ids[0]}", headers=manager_headers)
    assert r.status_code == 204
    with app.app_context():
        assert [x.storage_key for x in rows()] == ["attachments/a"]
        assert db.session.get(Attachment, ids[0]) is None


def test_deleting_an_attachment_removes_the_object_when_storage_works(
    app, client, manager_headers, task_with_attachments
):
    _, ids = task_with_attachments
    with app.app_context():
        get_storage_backend().upload("attachments/a", io.BytesIO(b"x"))
    assert client.delete(f"/api/v1/attachments/{ids[0]}", headers=manager_headers).status_code == 204
    with app.app_context():
        assert get_storage_backend().exists("attachments/a") is False
        assert rows() == []


def test_an_infected_file_that_cannot_be_removed_is_recorded_in_the_same_commit(app, task_with_attachments):
    _, ids = task_with_attachments
    with app.app_context(), failing_storage(), patch("src.tasks.scan_tasks.get_scan_backend") as scanner:
        get_storage_backend().upload("attachments/a", io.BytesIO(b"virus"))
        scanner.return_value.scan.return_value = ScanResult(clean=False, signature="Eicar")
        scan_attachment(ids[0])

        assert db.session.get(Attachment, ids[0]).scan_status == "infected"
        assert AuditLog.query.filter_by(action="scan_infected").count() == 1
        assert [(x.storage_key, x.reason) for x in rows()] == [("attachments/a", f"attachment {ids[0]} infected")]


# ── the retry ─────────────────────────────────────────────────────────────────────────────────────────


def _pending(key, attempts=0, due=True):
    row = PendingDeletion(
        storage_key=key,
        reason="test",
        attempts=attempts,
        next_attempt_at=utcnow() - timedelta(minutes=1) if due else utcnow() + timedelta(hours=1),
    )
    db.session.add(row)
    db.session.commit()
    return row.id


def _retry():
    return retry_pending_deletions()


def test_the_retry_removes_the_object_and_the_record(app):
    with app.app_context():
        backend = get_storage_backend()
        backend.upload("k/one", io.BytesIO(b"x"))
        _pending("k/one")

        summary = _retry()

        assert backend.exists("k/one") is False and rows() == []
        assert "removed 1" in summary


def test_a_missing_object_counts_as_removed(app):
    with app.app_context():
        _pending("k/never-existed")
        _retry()
        assert rows() == []


def test_a_failed_retry_counts_the_attempt_and_waits_longer_each_time(app):
    with app.app_context(), failing_storage():
        row_id = _pending("k/one")

        before = utcnow()
        _retry()
        first = db.session.get(PendingDeletion, row_id)
        assert first.attempts == 1 and first.last_error == "StorageError"
        assert before + timedelta(minutes=14) < first.next_attempt_at < before + timedelta(minutes=16)

        first.next_attempt_at = utcnow() - timedelta(minutes=1)
        db.session.commit()
        before = utcnow()
        _retry()
        second = db.session.get(PendingDeletion, row_id)
        assert second.attempts == 2
        assert before + timedelta(minutes=29) < second.next_attempt_at < before + timedelta(minutes=31)


def test_the_delay_stops_growing_at_twelve_hours(app):
    with app.app_context(), failing_storage():
        row_id = _pending("k/one", attempts=storage_cleanup.MAX_ATTEMPTS - 2)
        before = utcnow()
        _retry()
        row = db.session.get(PendingDeletion, row_id)
        assert row.next_attempt_at <= before + timedelta(hours=12, minutes=1)


def test_a_record_that_is_not_due_yet_is_left_alone(app):
    with app.app_context():
        backend = MagicMock()
        with patch("src.services.storage_cleanup.get_storage_backend", return_value=backend):
            _pending("k/one", due=False)
            _retry()
        backend.delete.assert_not_called()
        assert len(rows()) == 1


def test_a_record_that_used_up_its_attempts_is_kept_reported_and_not_retried(app, caplog):
    with app.app_context():
        backend = MagicMock()
        with patch("src.services.storage_cleanup.get_storage_backend", return_value=backend):
            _pending("k/stuck", attempts=storage_cleanup.MAX_ATTEMPTS)
            with caplog.at_level(logging.ERROR):
                summary = _retry()
        backend.delete.assert_not_called()
        assert len(rows()) == 1
        assert "1 gave up" in summary
        assert "k/stuck" in caplog.text and "gave up" in caplog.text


def test_the_last_allowed_attempt_that_fails_is_reported(app, caplog):
    with app.app_context(), failing_storage(), caplog.at_level(logging.ERROR):
        _pending("k/one", attempts=storage_cleanup.MAX_ATTEMPTS - 1)
        _retry()
        assert db.session.query(PendingDeletion).one().attempts == storage_cleanup.MAX_ATTEMPTS
    assert "k/one" in caplog.text and "giving up" in caplog.text


def test_one_run_handles_a_bounded_batch(app, monkeypatch):
    monkeypatch.setattr(storage_cleanup, "BATCH_SIZE", 2)
    with app.app_context():
        for i in range(3):
            _pending(f"k/{i}")
        _retry()
        assert len(rows()) == 1
        _retry()
        assert rows() == []


def test_the_retry_is_scheduled_by_beat(app):
    entry = celery.conf.beat_schedule["retry-pending-deletions"]
    assert entry["task"] == "tasks.retry_pending_deletions"


def test_a_key_another_delete_recorded_first_is_not_an_error(app, caplog):
    """Two deletes of the same key both pass the 'known' check; the second insert hits the unique index."""
    from sqlalchemy.exc import IntegrityError

    with app.app_context(), failing_storage(), caplog.at_level(logging.INFO):
        with patch.object(db.session, "commit", side_effect=IntegrityError("INSERT", {}, Exception("unique"))):
            assert remove_objects(["k/one"], "test") == ["k/one"]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR and "could not be recorded" in r.getMessage()]
    assert "already recorded" in caplog.text


def test_the_abandoned_records_are_named_up_to_a_bound_and_counted_in_full(app, monkeypatch, caplog):
    monkeypatch.setattr(storage_cleanup, "BATCH_SIZE", 3)
    with app.app_context(), caplog.at_level(logging.ERROR):
        for i in range(10):
            _pending(f"k/stuck-{i}", attempts=storage_cleanup.MAX_ATTEMPTS)
        summary = _retry()
    assert "10 gave up" in summary
    assert len([r for r in caplog.records if "gave up after" in r.getMessage()]) == 3
    assert "10 pending deletions in all" in caplog.text


# ── recording each key on its own ─────────────────────────────────────────────────────────────────────


def test_a_batch_with_an_already_recorded_key_still_records_the_new_key(app, caplog):
    """The unique index rejects the recorded key; that must not throw away the new key of the same batch."""
    with app.app_context():
        _pending("k/old")
    with app.app_context(), failing_storage(), caplog.at_level(logging.INFO):
        assert remove_objects(["k/old", "k/new"], "second delete") == ["k/old", "k/new"]
        assert sorted(x.storage_key for x in rows()) == ["k/new", "k/old"]
        assert PendingDeletion.query.filter_by(storage_key="k/old").count() == 1
        assert PendingDeletion.query.filter_by(storage_key="k/new").count() == 1
    assert "could not be recorded" not in caplog.text


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"), reason="savepoints need PostgreSQL"
)
def test_a_key_the_unique_index_refuses_does_not_lose_the_rest_of_the_batch(app, caplog):
    """A concurrent delete records the key between the pre-check and the insert: only that key is refused."""
    real_execute = db.session.execute
    blinded = []

    def pre_check_sees_nothing(statement, *args, **kwargs):
        text = str(statement)
        if text.startswith("SELECT pending_deletions.id"):
            blinded.append(text)
            return MagicMock(first=MagicMock(return_value=None))
        return real_execute(statement, *args, **kwargs)

    with app.app_context():
        _pending("k/old")
    with app.app_context(), failing_storage(), caplog.at_level(logging.INFO):
        with patch.object(db.session, "execute", side_effect=pre_check_sees_nothing):
            assert remove_objects(["k/old", "k/new"], "second delete") == ["k/old", "k/new"]
        assert len(blinded) == 2
        assert sorted(x.storage_key for x in rows()) == ["k/new", "k/old"]
    assert "1 object key(s) were already recorded" in caplog.text
    assert "could not be recorded" not in caplog.text


def test_a_key_recorded_by_the_caller_transaction_is_kept_with_commit_false(app):
    with app.app_context(), failing_storage():
        _pending("k/old")
        remove_objects(["k/old", "k/new"], "test", commit=False)
        db.session.commit()
        assert sorted(x.storage_key for x in rows()) == ["k/new", "k/old"]


# ── the retry holds no lock while it talks to storage ─────────────────────────────────────────────────


def test_the_retry_claims_its_rows_and_holds_no_transaction_during_the_storage_calls(app):
    seen = []

    def delete(key):
        seen.append(db.session().in_transaction())
        db.session.rollback()
        row = PendingDeletion.query.filter_by(storage_key=key).one()
        seen.append(row.next_attempt_at)
        db.session.rollback()

    backend = MagicMock()
    backend.delete.side_effect = delete
    with app.app_context(), patch("src.services.storage_cleanup.get_storage_backend", return_value=backend):
        _pending("k/one")
        before = utcnow()
        _retry()
        assert seen[0] is False  # no transaction (and so no row lock) is open across the call
        assert seen[1] > before + timedelta(seconds=storage_cleanup.CLAIM_SECONDS - 60)  # the claim lease
        assert rows() == []


def test_a_claimed_row_that_fails_gets_the_backoff_not_the_lease(app):
    with app.app_context(), failing_storage():
        row_id = _pending("k/one")
        before = utcnow()
        _retry()
        row = db.session.get(PendingDeletion, row_id)
        assert row.attempts == 1
        assert before + timedelta(minutes=14) < row.next_attempt_at < before + timedelta(minutes=16)
