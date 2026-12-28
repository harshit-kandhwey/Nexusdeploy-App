import json

from flask import jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import InvalidRequestError

from ...extensions import db
from ...models.audit_log import NOTE_REMOVED, AuditLog
from ...models.preload import time_entries_to_dicts
from ...models.task import Task
from ...models.time_entry import TimeEntry
from ...schemas import load_body
from ...schemas.time_entries import TimeEntryCreate, TimeEntryUpdate
from ...utils.decorators import get_current_user_or_401, jwt_or_api_key_required, not_found
from ...utils.etag import compute_etag, if_match_mismatch
from . import api_v1


def _task_or_denied(task_id, user):
    """The task, or an error response if it doesn't exist or the caller can't see it —
    the same visibility rule every other task sub-resource route uses."""
    task = db.get_or_404(Task, task_id)
    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return None, not_found()
    return task, None


def _entry_to_change(entry_id, user):
    """
    The time entry the caller may edit or delete, or an error response. Task visibility is checked first, so an
    author who has since lost access to the task gets the same 404 as for a missing entry; then only the author,
    a manager or an admin may go on (403). Nothing is locked here: see _lock_entry.
    """
    entry = db.get_or_404(TimeEntry, entry_id)
    _, error_response = _task_or_denied(entry.task_id, user)
    if error_response:
        return None, error_response
    if entry.user_id != user.id and user.role not in ("admin", "manager"):
        return None, (jsonify({"error": "Insufficient permissions"}), 403)
    return entry, None


def _lock_entry(entry):
    """Lock the row and re-read it, so the old values audited are the committed ones. False if it was deleted."""
    try:
        db.session.refresh(entry, with_for_update=True)
    except InvalidRequestError:
        return False
    return True


def _audited_values(entry):
    return {"minutes": entry.minutes, "note": entry.note}


def _versioned(entry):
    """The values that can change, for the ETag. As JSON, so that no note and the note "None" differ."""
    return json.dumps(_audited_values(entry))


def _entry_response(entry, status):
    response = jsonify(entry.to_dict())
    response.headers["ETag"] = compute_etag(entry, _versioned(entry))
    return response, status


def _precondition_failed():
    return jsonify({"error": "If-Match did not match the current version of this time entry"}), 412


def _without_an_erased_note(entry, changes):
    """Erasure removes the author's note text from the trail; a later edit must not write it back."""
    if "note" in changes and entry.user.is_erased:
        return {**changes, "note": NOTE_REMOVED}
    return changes


@api_v1.route("/tasks/<int:task_id>/time-entries", methods=["GET"])
@jwt_required()
def get_time_entries(task_id):
    """
    List a task's time entries (G4)
    ---
    tags:
      - Time entries
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The task's time entries, each with an etag to send as If-Match when correcting or deleting it
      403:
        description: Access denied (not your team)
      404:
        description: Task not found
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task, error_response = _task_or_denied(task_id, user)
    if error_response:
        return error_response

    return (
        jsonify(
            {
                "time_entries": [
                    {**body, "etag": compute_etag(entry, _versioned(entry))}
                    for entry, body in zip(task.time_entries, time_entries_to_dicts(task.time_entries))
                ],
                "total_minutes": sum(e.minutes for e in task.time_entries),
            }
        ),
        200,
    )


@api_v1.route("/tasks/<int:task_id>/time-entries", methods=["POST"])
@jwt_or_api_key_required
def create_time_entry(task_id):
    """
    Log time against a task (G4). A wrong entry can be corrected or removed afterwards
    (PUT or DELETE /time-entries/{entry_id}).
    ---
    tags:
      - Time entries
    security:
      - Bearer: []
      - ApiKeyAuth: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - minutes
          properties:
            minutes:
              type: integer
              description: Minutes spent, 1 to 1440 (24h) per entry.
            note:
              type: string
    responses:
      201:
        description: Time entry logged, with its ETag
      400:
        description: Validation error
      403:
        description: A read-scope API key, or the account is disabled
      404:
        description: Task not found
    """
    user, error_response = get_current_user_or_401(allow_api_key_scope="write")
    if error_response:
        return error_response

    task, error_response = _task_or_denied(task_id, user)
    if error_response:
        return error_response

    data = load_body(TimeEntryCreate)

    entry = TimeEntry(task_id=task.id, user_id=user.id, minutes=data["minutes"], note=data["note"])
    db.session.add(entry)
    db.session.flush()  # assigns entry.id for the audit row
    db.session.add(
        AuditLog(
            user_id=user.id,
            action="created",
            entity_type="time_entry",
            entity_id=entry.id,
            changes={"task_id": task.id, "minutes": entry.minutes},
            ip_address=request.remote_addr,
        )
    )
    db.session.commit()

    return _entry_response(entry, 201)


@api_v1.route("/time-entries/<int:entry_id>", methods=["PUT"])
@jwt_required()
def update_time_entry(entry_id):
    """
    Correct a time entry: its minutes, its note or both (the author, or a manager/admin with access to the task).
    ---
    tags:
      - Time entries
    security:
      - Bearer: []
    parameters:
      - name: entry_id
        in: path
        type: integer
        required: true
      - name: If-Match
        in: header
        type: string
        required: false
        description: The entry's current ETag. A mismatch means it changed since you read it.
      - name: body
        in: body
        required: true
        schema:
          type: object
          properties:
            minutes:
              type: integer
              description: Minutes spent, 1 to 1440 (24h) per entry.
            note:
              type: string
              description: Pass null to clear the note.
    responses:
      200:
        description: The entry as it now is, with its new ETag
      400:
        description: Validation error
      403:
        description: Neither the entry's author nor a manager or admin
      404:
        description: No such record, or it belongs to another team
      409:
        description: The change conflicted with a concurrent one; retry the request
      412:
        description: If-Match did not match the entry's current ETag
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    user_id = user.id

    entry, error_response = _entry_to_change(entry_id, user)
    if error_response:
        return error_response

    # Locked (and re-read) before the If-Match check, so two requests cannot both pass it.
    if not _lock_entry(entry):
        return not_found()
    if if_match_mismatch(request, entry, _versioned(entry)):
        return _precondition_failed()

    data = load_body(TimeEntryUpdate, partial=True)

    old = _audited_values(entry)
    changes = {field: {"old": old[field], "new": value} for field, value in data.items() if old[field] != value}
    if changes:
        for field, change in changes.items():
            setattr(entry, field, change["new"])
        db.session.add(
            AuditLog(
                user_id=user_id,
                action="updated",
                entity_type="time_entry",
                entity_id=entry.id,
                changes={
                    "task_id": entry.task_id,
                    "user_id": entry.user_id,
                    **_without_an_erased_note(entry, changes),
                },
                ip_address=request.remote_addr,
            )
        )
    db.session.commit()

    return _entry_response(entry, 200)


@api_v1.route("/time-entries/<int:entry_id>", methods=["DELETE"])
@jwt_required()
def delete_time_entry(entry_id):
    """
    Delete a time entry (the author, or a manager/admin with access to the task). The audit log keeps its values
    (the note only until the author is erased).
    ---
    tags:
      - Time entries
    security:
      - Bearer: []
    parameters:
      - name: entry_id
        in: path
        type: integer
        required: true
      - name: If-Match
        in: header
        type: string
        required: false
        description: The entry's current ETag. A mismatch means it changed since you read it.
    responses:
      204:
        description: Deleted
      403:
        description: Neither the entry's author nor a manager or admin
      404:
        description: No such record, or it belongs to another team
      409:
        description: The change conflicted with a concurrent one; retry the request
      412:
        description: If-Match did not match the entry's current ETag
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response
    user_id = user.id

    entry, error_response = _entry_to_change(entry_id, user)
    if error_response:
        return error_response
    if not _lock_entry(entry):
        return not_found()
    if if_match_mismatch(request, entry, _versioned(entry)):
        return _precondition_failed()

    db.session.add(
        AuditLog(
            user_id=user_id,
            action="deleted",
            entity_type="time_entry",
            entity_id=entry.id,
            changes={
                "task_id": entry.task_id,
                "user_id": entry.user_id,
                **_without_an_erased_note(entry, _audited_values(entry)),
            },
            ip_address=request.remote_addr,
        )
    )
    db.session.delete(entry)
    db.session.commit()

    return "", 204
