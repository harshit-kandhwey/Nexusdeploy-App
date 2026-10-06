"""F1: the scan task sets scan_status from the ScanBackend's verdict, deletes an
infected file from storage, retries a backend failure, and lands on "error" (not
silently "clean") once retries are exhausted."""

import io
from unittest.mock import patch

import pytest

from src.adapters.scan.base import ScanError, ScanResult
from src.adapters.storage.base import StorageError
from src.extensions import db
from src.models.attachment import Attachment
from src.models.audit_log import AuditLog
from src.models.project import Project
from src.models.task import Task
from src.models.team import Team
from src.models.user import User
from src.tasks.scan_tasks import scan_attachment


@pytest.fixture
def attachment(app, auth_headers):
    with app.app_context():
        team = Team.query.first()
        project = Project(name="P", team_id=team.id)
        db.session.add(project)
        db.session.commit()
        user = User.query.first()
        task = Task(title="T", project_id=project.id, creator_id=user.id)
        db.session.add(task)
        db.session.commit()

        from src.adapters.storage import get_storage_backend

        get_storage_backend().upload("attachments/1/x-doc.pdf", io.BytesIO(b"content"))

        a = Attachment(
            filename="doc.pdf",
            file_size=7,
            mime_type="application/pdf",
            storage_key="attachments/1/x-doc.pdf",
            task_id=task.id,
            uploaded_by=user.id,
        )
        db.session.add(a)
        db.session.commit()
        return a.id


def test_a_clean_result_marks_the_attachment_clean(app, attachment):
    with app.app_context(), patch("src.tasks.scan_tasks.get_scan_backend") as mock_get_scan:
        mock_get_scan.return_value.scan.return_value = ScanResult(clean=True)
        scan_attachment(attachment)

        assert db.session.get(Attachment, attachment).scan_status == "clean"


def test_an_infected_result_marks_the_attachment_infected_and_removes_it(app, attachment):
    with app.app_context():
        from src.adapters.storage import get_storage_backend

        storage_key = db.session.get(Attachment, attachment).storage_key
        assert get_storage_backend().exists(storage_key) is True

    with app.app_context(), patch("src.tasks.scan_tasks.get_scan_backend") as mock_get_scan:
        mock_get_scan.return_value.scan.return_value = ScanResult(clean=False, signature="Eicar-Test-Signature")
        scan_attachment(attachment)

        row = db.session.get(Attachment, attachment)
        assert row.scan_status == "infected"

    with app.app_context():
        from src.adapters.storage import get_storage_backend

        assert get_storage_backend().exists(storage_key) is False


def test_an_infected_result_writes_an_audit_log(app, attachment):
    with app.app_context(), patch("src.tasks.scan_tasks.get_scan_backend") as mock_get_scan:
        mock_get_scan.return_value.scan.return_value = ScanResult(clean=False, signature="Eicar-Test-Signature")
        scan_attachment(attachment)

        entry = AuditLog.query.filter_by(entity_type="attachment", action="scan_infected").first()
        assert entry is not None
        assert entry.changes["signature"] == "Eicar-Test-Signature"


def test_a_missing_attachment_is_a_no_op(app):
    with app.app_context():
        # Must not raise for an id that does not exist (e.g. deleted before the task ran).
        scan_attachment(999999)


def test_a_scan_backend_failure_retries_then_lands_on_error(app, attachment):
    with app.app_context(), patch("src.tasks.scan_tasks.get_scan_backend") as mock_get_scan:
        mock_get_scan.return_value.scan.side_effect = ScanError("clamd unreachable")

        # apply(throw=False) runs the task synchronously through Celery's own retry
        # machinery, so self.retry()/MaxRetriesExceededError behave as in production
        # rather than raising Retry as an uncaught exception in the test.
        scan_attachment.apply(args=[attachment], throw=False)

        row = db.session.get(Attachment, attachment)
        assert row.scan_status == "error"


def test_a_scan_backend_failure_writes_an_audit_log_once_retries_are_exhausted(app, attachment):
    with app.app_context(), patch("src.tasks.scan_tasks.get_scan_backend") as mock_get_scan:
        mock_get_scan.return_value.scan.side_effect = ScanError("clamd unreachable")

        scan_attachment.apply(args=[attachment], throw=False)

        entry = AuditLog.query.filter_by(entity_type="attachment", action="scan_failed").first()
        assert entry is not None


def test_a_storage_open_failure_is_treated_the_same_as_a_scan_failure(app, attachment):
    with app.app_context(), patch("src.tasks.scan_tasks.get_storage_backend") as mock_get_storage:
        mock_get_storage.return_value.open.side_effect = StorageError("object missing")

        scan_attachment.apply(args=[attachment], throw=False)

        assert db.session.get(Attachment, attachment).scan_status == "error"


def test_a_redelivered_scan_keeps_an_infected_verdict(app, attachment):
    # Regression: a redelivery on an already-infected attachment re-opened the deleted object,
    # failed, and overwrote "infected" with "error". A decided attachment must not be rescanned.
    with app.app_context():
        db.session.get(Attachment, attachment).scan_status = "infected"
        db.session.commit()

    with app.app_context(), patch("src.tasks.scan_tasks.get_scan_backend") as mock_get_scan:
        mock_get_scan.return_value.scan.side_effect = ScanError("backend down")
        scan_attachment(attachment)

        assert mock_get_scan.return_value.scan.call_count == 0
        assert db.session.get(Attachment, attachment).scan_status == "infected"


def test_the_scan_failed_audit_row_holds_the_error_class_not_its_message(app, attachment):
    with app.app_context(), patch("src.tasks.scan_tasks.get_scan_backend") as mock_get_scan:
        mock_get_scan.return_value.scan.side_effect = ScanError("clamd at 10.1.2.3:3310 refused attachments/9/x")

        scan_attachment.apply(args=[attachment], throw=False)

        entry = AuditLog.query.filter_by(entity_type="attachment", action="scan_failed").first()
        assert entry.changes == {"scan_status": "error", "reason": "ScanError"}
