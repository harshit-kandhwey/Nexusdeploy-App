import uuid

from flask import current_app, jsonify, redirect, request, send_file
from flask_jwt_extended import jwt_required
from sqlalchemy import func

from ...adapters.storage import StorageError, get_storage_backend
from ...extensions import db, limiter
from ...models.attachment import Attachment
from ...models.audit_log import AuditLog
from ...models.preload import attachments_to_dicts
from ...models.task import Task
from ...services.storage_cleanup import remove_objects
from ...utils.decorators import get_current_user_or_401, not_found, role_required
from ...utils.validation import (
    ATTACHMENT_ALLOWED_MIME_TYPES,
    ATTACHMENT_MAX_BYTES,
    ValidationError,
    content_matches_type,
    storage_name,
    validate_text,
)
from . import api_v1


def _check_task_access(user, task):
    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return not_found()
    return None


@api_v1.route("/tasks/<int:task_id>/attachments", methods=["GET"])
@jwt_required()
def get_attachments(task_id):
    """
    Get all attachments for a task
    ---
    tags:
      - Attachments
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The task's attachments
      404:
        description: No such record, or it belongs to another team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task = db.get_or_404(Task, task_id)
    denied = _check_task_access(user, task)
    if denied:
        return denied

    return (
        jsonify(
            {
                "attachments": attachments_to_dicts(task.attachments),
                "count": len(task.attachments),
            }
        ),
        200,
    )


@api_v1.route("/tasks/<int:task_id>/attachments", methods=["POST"])
@jwt_required()
@limiter.limit(lambda: f"{current_app.config['ATTACHMENT_UPLOADS_PER_HOUR']} per hour")
def create_attachment(task_id):
    """
    Upload an attachment to a task
    ---
    tags:
      - Attachments
    security:
      - Bearer: []
    consumes:
      - multipart/form-data
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
      - name: file
        in: formData
        type: file
        required: true
    responses:
      201:
        description: Attachment created; scan_status is "pending" until the scan task runs
      400:
        description: No file, or a file type that is not allowed
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    user_id = user.id

    task = db.get_or_404(Task, task_id)
    denied = _check_task_access(user, task)
    if denied:
        return denied

    # Override the app-wide MAX_CONTENT_LENGTH (sized for JSON bodies) before
    # Werkzeug parses the multipart body, so a request under ATTACHMENT_MAX_BYTES
    # isn't rejected before this route even sees it. A little headroom above
    # ATTACHMENT_MAX_BYTES for the multipart boundary/headers means a file just
    # over the limit gets this route's own 400, not Werkzeug's bare 413 — while
    # a wildly oversized body is still stopped by Werkzeug before it's buffered.
    request.max_content_length = ATTACHMENT_MAX_BYTES + 8192

    file = request.files.get("file")
    if file is None or not file.filename:
        raise ValidationError("file is required")
    # The name is stored as sent (String(255)); NUL or a longer name would fail at the database.
    filename = validate_text(file.filename, "filename", 255, strip=False)
    # validate_text lets tab, CR and LF through for multi-line text; in a file name they only break the
    # Content-Disposition header of the download (a 500 for everyone who then asks for the file).
    if any(ord(character) < 32 or ord(character) == 127 for character in filename):
        raise ValidationError("filename must not contain control characters")

    content_type = file.content_type or "application/octet-stream"
    if content_type not in ATTACHMENT_ALLOWED_MIME_TYPES:
        raise ValidationError(f"file type {content_type!r} is not allowed")

    # file.content_length is the multipart part's own declared size, not always
    # populated; measure precisely by seeking, since the allow-list check above
    # is cheap but the size check must not trust a client-supplied header alone.
    file.stream.seek(0, 2)
    size = file.stream.tell()
    file.stream.seek(0)
    if size > ATTACHMENT_MAX_BYTES:
        raise ValidationError(f"file exceeds the {ATTACHMENT_MAX_BYTES}-byte limit")
    if size == 0:
        raise ValidationError("file must not be empty")
    # A soft ceiling: uploads in flight at the same moment can each pass it before either is saved.
    quota = current_app.config["ATTACHMENT_QUOTA_BYTES"]
    used = db.session.query(func.coalesce(func.sum(Attachment.file_size), 0)).filter_by(uploaded_by=user_id).scalar()
    if used + size > quota:
        return jsonify({"error": f"Storage quota of {quota} bytes would be exceeded; delete an attachment first"}), 413
    # The declared type must match the bytes: a file declared as a PDF is served back as a PDF.
    head = file.stream.read(8192)
    file.stream.seek(0)
    if not content_matches_type(content_type, head):
        raise ValidationError(f"file content does not match its declared type {content_type!r}")

    storage_key = f"attachments/{task_id}/{uuid.uuid4()}-{storage_name(filename)}"
    storage = get_storage_backend()
    try:
        storage.upload(storage_key, file.stream, content_type=content_type)
    except StorageError as e:
        current_app.logger.error("attachment upload failed: %s", e)
        return jsonify({"error": "Could not store the file"}), 502

    attachment = Attachment(
        filename=filename,
        file_size=size,
        mime_type=content_type,
        storage_key=storage_key,
        task_id=task_id,
        uploaded_by=user_id,
    )
    db.session.add(attachment)
    db.session.flush()

    audit = AuditLog(
        user_id=user_id,
        action="created",
        entity_type="attachment",
        entity_id=attachment.id,
        changes={"filename": attachment.filename, "task_id": task_id},
        ip_address=request.remote_addr,
    )
    db.session.add(audit)
    db.session.commit()

    # After the commit: the row (and the uploaded object) must exist before the
    # scan task can find them. A broker failure must not fail a saved upload —
    # the attachment stays "pending" and is simply never scanned automatically.
    from ...tasks.scan_tasks import scan_attachment

    try:
        scan_attachment.delay(attachment.id)
    except Exception:
        current_app.logger.exception("Could not queue the scan for attachment %s", attachment.id)

    return jsonify(attachment.to_dict()), 201


@api_v1.route("/attachments/<int:attachment_id>/download", methods=["GET"])
@jwt_required()
def download_attachment(attachment_id):
    """
    Download an attachment. Refused unless it has been scanned clean.
    ---
    tags:
      - Attachments
    security:
      - Bearer: []
    parameters:
      - name: attachment_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The file
      302:
        description: Redirect to a short-lived download URL
      404:
        description: No such record, or it belongs to another team
      409:
        description: Not scanned clean
      502:
        description: Storage could not return the file
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    attachment = db.get_or_404(Attachment, attachment_id)
    denied = _check_task_access(user, attachment.task)
    if denied:
        return denied

    if attachment.scan_status != "clean":
        return jsonify({"error": f"File is not available for download (scan_status={attachment.scan_status})"}), 409

    storage = get_storage_backend()
    try:
        url = storage.download_url(attachment.storage_key, filename=attachment.filename)
    except StorageError as e:
        current_app.logger.error("attachment download failed: %s", e)
        return jsonify({"error": "Could not retrieve the file"}), 502
    if url:
        return redirect(url)

    try:
        fileobj = storage.open(attachment.storage_key)
    except StorageError as e:
        current_app.logger.error("attachment download failed: %s", e)
        return jsonify({"error": "Could not retrieve the file"}), 502

    return send_file(
        fileobj,
        mimetype=attachment.mime_type,
        download_name=attachment.filename,
        as_attachment=True,
        conditional=False,
    )


@api_v1.route("/attachments/<int:attachment_id>", methods=["DELETE"])
@jwt_required()
@role_required(["admin", "manager"])
def delete_attachment(attachment_id):
    """
    Delete an attachment
    ---
    tags:
      - Attachments
    security:
      - Bearer: []
    parameters:
      - name: attachment_id
        in: path
        type: integer
        required: true
    responses:
      204:
        description: Deleted
      404:
        description: No such record, or it belongs to another team
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    user_id = user.id

    attachment = db.get_or_404(Attachment, attachment_id)
    denied = _check_task_access(user, attachment.task)
    if denied:
        return denied

    # Commit the row delete first: if the commit fails the object is still referenced, so nothing
    # is orphaned. The reverse order left a row pointing at a deleted object when the commit failed.
    storage_key = attachment.storage_key
    audit = AuditLog(
        user_id=user_id,
        action="deleted",
        entity_type="attachment",
        entity_id=attachment.id,
        changes={"filename": attachment.filename, "task_id": attachment.task_id},
        ip_address=request.remote_addr,
    )
    db.session.add(audit)
    db.session.delete(attachment)
    db.session.commit()

    # The row is gone, so the delete is final for the client. A storage failure now leaves only an
    # unreferenced object, which is recorded for beat to retry rather than reported as a failed delete.
    remove_objects([storage_key], f"attachment {attachment_id} deleted")

    return "", 204
