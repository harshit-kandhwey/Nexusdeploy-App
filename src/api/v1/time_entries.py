from flask import jsonify, request
from flask_jwt_extended import jwt_required

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.preload import time_entries_to_dicts
from ...models.task import Task
from ...models.time_entry import TimeEntry
from ...schemas import load_body
from ...schemas.time_entries import TimeEntryCreate
from ...utils.decorators import get_current_user_or_401, jwt_or_api_key_required, not_found
from . import api_v1


def _task_or_denied(task_id, user):
    """The task, or an error response if it doesn't exist or the caller can't see it —
    the same visibility rule every other task sub-resource route uses."""
    task = db.get_or_404(Task, task_id)
    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return None, not_found()
    return task, None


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
        description: The task's time entries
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
                "time_entries": time_entries_to_dicts(task.time_entries),
                "total_minutes": sum(e.minutes for e in task.time_entries),
            }
        ),
        200,
    )


@api_v1.route("/tasks/<int:task_id>/time-entries", methods=["POST"])
@jwt_or_api_key_required
def create_time_entry(task_id):
    """
    Log time against a task (G4). Entries are not editable or deletable once logged —
    the same immutable-log approach as comments; a correction is a new (possibly negative-
    intent, i.e. smaller) entry, not an edit of an old one.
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
        description: Time entry logged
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

    return jsonify(entry.to_dict()), 201
