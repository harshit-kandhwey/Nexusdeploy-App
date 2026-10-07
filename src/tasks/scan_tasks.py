from flask import current_app

from ..adapters.scan import ScanError, get_scan_backend
from ..adapters.storage import StorageError, get_storage_backend
from ..extensions import celery, db
from ..models.attachment import Attachment
from ..models.audit_log import AuditLog
from ..services.storage_cleanup import remove_objects


@celery.task(name="tasks.scan_attachment", bind=True, max_retries=3, default_retry_delay=30)
def scan_attachment(self, attachment_id):
    """
    Scan an uploaded attachment and set its scan_status. Idempotent: re-reads
    the attachment fresh each run, and a re-run on an already-decided
    attachment (clean/infected) just confirms the same verdict again — the
    upload route never queues this twice for the same object, but at-least-
    once delivery means it could still be redelivered.

    A ScanError (backend unreachable, protocol error) retries with backoff;
    after the retries are exhausted the attachment is left "error" rather
    than silently "clean" — quarantined until an operator looks at it.
    """
    attachment = db.session.get(Attachment, attachment_id)
    if not attachment:
        current_app.logger.warning("scan_attachment: attachment %s not found", attachment_id)
        return

    # A redelivery after a verdict was recorded must not re-scan: the infected object is already
    # deleted, so the re-scan would fail and overwrite "infected" with "error", losing the finding.
    if attachment.scan_status in ("clean", "infected"):
        current_app.logger.info(
            "scan_attachment: attachment %s already decided (%s)", attachment_id, attachment.scan_status
        )
        return

    storage = get_storage_backend()
    scanner = get_scan_backend()

    try:
        with storage.open(attachment.storage_key) as fileobj:
            result = scanner.scan(fileobj)
    except (StorageError, ScanError) as exc:
        current_app.logger.warning("scan_attachment: attachment %s scan failed: %s", attachment_id, exc)
        try:
            raise self.retry(exc=exc)
        # Celery's retry() re-raises the ORIGINAL exception once max_retries is
        # exhausted (not MaxRetriesExceededError -- that only happens with an
        # explicit retry(throw=False) call, which this isn't), so retries-exhausted
        # and "some other unhandled StorageError/ScanError" are the same branch here.
        except (StorageError, ScanError):
            attachment.scan_status = "error"
            db.session.add(
                AuditLog(
                    user_id=attachment.uploaded_by,
                    action="scan_failed",
                    entity_type="attachment",
                    entity_id=attachment.id,
                    # The class only: the message can carry a storage key or an endpoint address from the backend.
                    changes={"scan_status": "error", "reason": type(exc).__name__},
                )
            )
            db.session.commit()
        return

    attachment.scan_status = "clean" if result.clean else "infected"
    if not result.clean:
        current_app.logger.warning(
            "scan_attachment: attachment %s is infected (%s); removing from storage",
            attachment_id,
            result.signature,
        )
        # A failed removal is recorded for retry in the same commit as the verdict (an infected file must not
        # stay in storage).
        remove_objects([attachment.storage_key], f"attachment {attachment_id} infected", commit=False)
        db.session.add(
            AuditLog(
                user_id=attachment.uploaded_by,
                action="scan_infected",
                entity_type="attachment",
                entity_id=attachment.id,
                changes={"scan_status": "infected", "signature": result.signature},
            )
        )
    db.session.commit()
