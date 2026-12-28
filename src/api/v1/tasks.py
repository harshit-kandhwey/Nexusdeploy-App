from flask import current_app, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy import false
from sqlalchemy.exc import InvalidRequestError

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.preload import tasks_to_dicts
from ...models.project import Project
from ...models.task import Task
from ...models.types import utcnow
from ...models.user import User
from ...schemas import load_body
from ...schemas.tasks import TaskCreate, TaskUpdate
from ...services import idempotency
from ...services.storage_cleanup import remove_objects
from ...utils.decorators import get_current_user_or_401, jwt_or_api_key_required, not_found, role_required
from ...utils.etag import body_fingerprint, compute_etag, if_match_mismatch
from ...utils.pagination import cursor_paginate, encode_cursor, parse_pagination
from ...utils.validation import (
    TASK_PRIORITIES,
    TASK_STATUSES,
    ValidationError,
    parse_int,
    read_json,
    resolve_entity,
    validate_status_transition,
)
from . import api_v1

# One answer for an assignee that does not exist, is on another team, or is inactive: the caller learns nothing
# about which user ids exist elsewhere.
ASSIGNEE_REFUSED = "assignee_id must be an active member of the project's team"
PARENT_REFUSED = "parent_task_id must be a task of the same project"


def _assignee_for(value, project):
    """The user a task may be assigned to: an active member of its project's team (anyone else could not see it)."""
    assignee = db.session.get(User, parse_int(value, "assignee_id"))
    if assignee is None or assignee.team_id is None or assignee.team_id != project.team_id or not assignee.is_active:
        raise ValidationError(ASSIGNEE_REFUSED)
    return assignee


def _parent_for(value, project):
    """The task a subtask hangs under: one of the same project. A missing id and another project's read alike."""
    parent = db.session.get(Task, parse_int(value, "parent_task_id"))
    if parent is None or parent.project_id != project.id:
        raise ValidationError(PARENT_REFUSED)
    return parent


def _check_parent_task(parent, task, project):
    """
    G4 subtasks are single-level by design: no nesting past one, so a parent-of-a-parent
    chain (and the cycle detection it would need) is out of scope. Also enforced: the parent
    must be in the same project (mirrors _assignee_for's team-boundary reasoning), and
    a task cannot be its own parent.
    """
    if task is not None and parent.id == task.id:
        raise ValidationError("parent_task_id cannot be the task itself")
    if parent.project_id != project.id:
        raise ValidationError(PARENT_REFUSED)
    if parent.parent_task_id is not None:
        raise ValidationError("parent_task_id cannot itself be a subtask")
    if task is not None and task.subtasks:
        raise ValidationError("a task with subtasks cannot itself become a subtask")


def _etag_parts(task):
    """
    What a task's ETag covers besides id and updated_at: everything GET /tasks/{id} returns, comments and
    attachments included, since counts, names and those lists change without moving the task's updated_at.
    PUT answers without the two lists but must give the same tag as the next GET.
    """
    return body_fingerprint(task.to_dict(include_comments=True))


def _queue_assignment_email(task_id, assignee_id):
    """
    Queue the assignment email. Call it only after the commit: the worker may run
    before an earlier call would have committed, and would then read a task that
    is not there or still has the old assignee. A broker failure is logged, not
    raised: the change is already saved and must not turn into a 500.
    """
    from ...tasks.email_tasks import send_task_assignment_email

    try:
        send_task_assignment_email.delay(task_id, assignee_id)
    except Exception:
        current_app.logger.exception("Could not queue the assignment email for task %s", task_id)


def _queue_webhook_task_assigned(task):
    """
    The one webhook path (G2). Same after-commit, log-not-raise discipline as
    _queue_assignment_email: a broker failure must not turn an already-saved change into a 500.
    """
    from ...tasks.webhook_tasks import deliver_webhook

    try:
        deliver_webhook.delay(
            "task.assigned",
            {
                "task_id": task.id,
                "title": task.title,
                "project_id": task.project_id,
                "assignee_id": task.assignee_id,
            },
        )
    except Exception:
        current_app.logger.exception("Could not queue the webhook for task %s", task.id)


@api_v1.route("/tasks", methods=["GET"])
@jwt_required()
def get_tasks():
    """
    Get all tasks with pagination and filtering
    ---
    tags:
      - Tasks
    security:
      - Bearer: []
    parameters:
      - name: page
        in: query
        type: integer
        default: 1
      - name: per_page
        in: query
        type: integer
        default: 20
      - name: status
        in: query
        type: string
      - name: priority
        in: query
        type: string
      - name: project_id
        in: query
        type: integer
      - name: assignee_id
        in: query
        type: integer
      - name: cursor
        in: query
        type: string
        description: >
          Opt-in keyset pagination (G7). When present, page/per_page are ignored and the
          response has no total/pages/current_page, only tasks and next_cursor. Every page
          (offset or cursor) carries next_cursor, so a client can switch to cursor mode from
          any response.
    responses:
      200:
        description: List of tasks
      400:
        description: An id filter is not an integer, or cursor is not a valid token
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    query = Task.query

    # The id filters are coerced with type=int: passing the raw string through
    # to the query sends a non-numeric value to an integer column, which
    # Postgres rejects with a DataError — a 500 for what is really a bad request.
    # A value that is not one of the allowed ones matches nothing (an empty page, as before) without being sent
    # to the database: a NUL byte in it is a driver error there.
    status = request.args.get("status")
    if status:
        query = query.filter_by(status=status) if status in TASK_STATUSES else query.filter(false())

    priority = request.args.get("priority")
    if priority:
        query = query.filter_by(priority=priority) if priority in TASK_PRIORITIES else query.filter(false())

    if request.args.get("project_id"):
        project_id = request.args.get("project_id", type=int)
        if project_id is None:
            return jsonify({"error": "project_id must be an integer"}), 400
        query = query.filter_by(project_id=project_id)

    if request.args.get("assignee_id"):
        assignee_id = request.args.get("assignee_id", type=int)
        if assignee_id is None:
            return jsonify({"error": "assignee_id must be an integer"}), 400
        query = query.filter_by(assignee_id=assignee_id)

    if user.role != "admin":
        team_project_ids = [p.id for p in user.team.projects] if user.team else []
        query = query.filter(Task.project_id.in_(team_project_ids))

    page, per_page = parse_pagination(request.args)

    cursor_param = request.args.get("cursor")
    if cursor_param:
        items, next_cursor, error_message = cursor_paginate(query, Task, cursor_param, per_page)
        if error_message:
            return jsonify({"error": error_message}), 400
        return jsonify({"tasks": tasks_to_dicts(items), "next_cursor": next_cursor}), 200

    tasks = query.order_by(Task.created_at.desc(), Task.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    next_cursor = None
    if tasks.items and tasks.has_next:
        last = tasks.items[-1]
        next_cursor = encode_cursor(last.created_at, last.id)

    return (
        jsonify(
            {
                "tasks": tasks_to_dicts(tasks.items),
                "total": tasks.total,
                "pages": tasks.pages,
                "current_page": tasks.page,
                "next_cursor": next_cursor,
            }
        ),
        200,
    )


@api_v1.route("/tasks/<int:task_id>", methods=["GET"])
@jwt_required()
def get_task(task_id):
    """
    Get task by ID
    ---
    tags:
      - Tasks
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: Task details, with its ETag (it changes when any returned field does, comments and counts included)
      404:
        description: Task not found
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task = db.get_or_404(Task, task_id)

    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return not_found()

    body = task.to_dict(include_comments=True)
    response = jsonify(body)
    response.headers["ETag"] = compute_etag(task, body_fingerprint(body))
    return response, 200


@api_v1.route("/tasks/<int:task_id>/subtasks", methods=["GET"])
@jwt_required()
def get_subtasks(task_id):
    """
    List a task's subtasks (G4)
    ---
    tags:
      - Tasks
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: The task's subtasks
      404:
        description: Task not found
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    task = db.get_or_404(Task, task_id)

    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return not_found()

    return (
        jsonify(
            {
                "subtasks": tasks_to_dicts(task.subtasks),
                "count": len(task.subtasks),
            }
        ),
        200,
    )


@api_v1.route("/tasks", methods=["POST"])
@jwt_or_api_key_required
def create_task():
    """
    Create a new task
    ---
    tags:
      - Tasks
    security:
      - Bearer: []
      - ApiKeyAuth: []
    parameters:
      - name: body
        in: body
        required: true
        schema:
          type: object
          required:
            - title
            - project_id
          properties:
            title:
              type: string
            description:
              type: string
            priority:
              type: string
              enum: [low, medium, high, critical]
            project_id:
              type: integer
            assignee_id:
              type: integer
            due_date:
              type: string
              format: date-time
            labels:
              type: array
              items:
                type: string
            parent_task_id:
              type: integer
              description: Makes this task a subtask. The parent must be in the same project, not itself a subtask.
      - name: Idempotency-Key
        in: header
        type: string
        required: false
        description: A retry with the same key and body replays the first response instead of creating a second task.
    responses:
      201:
        description: Task created
      400:
        description: Validation error
      409:
        description: The Idempotency-Key was reused with a different body, or a request with it is still running
      403:
        description: Access denied (not your team), a read-scope API key, or a disabled account
    """
    user, error_response = get_current_user_or_401(allow_api_key_scope="write")
    if error_response:
        return error_response

    user_id = user.id

    idempotency_key = request.headers.get("Idempotency-Key")
    raw_body = read_json(request) or {}
    if idempotency_key:
        cached_status, cached_body = idempotency.begin(user_id, "POST /tasks", idempotency_key, raw_body)
        if cached_status is not None:
            return jsonify(cached_body), cached_status

    # The key stays reserved while this request runs. One that ends without a created resource (a 4xx, an
    # error) gives it back, so the client can correct the request and retry with the same key.
    try:
        result = _create_task(user, user_id)
    except BaseException:
        if idempotency_key:
            idempotency.release(user_id, "POST /tasks", idempotency_key)
        raise
    response, status = result if isinstance(result, tuple) else (result, result.status_code)
    if idempotency_key:
        if status == 201:
            idempotency.finish(user_id, "POST /tasks", idempotency_key, raw_body, 201, response.get_json())
        else:
            idempotency.release(user_id, "POST /tasks", idempotency_key)
    return result


def _create_task(user, user_id):
    data = load_body(TaskCreate)
    # Access is decided before any other reference is resolved: otherwise a caller outside the
    # team could infer another team's projects, assignees or parent tasks from differing 400s.
    # A project that does not exist answers the same 403 as one on another team.
    project = db.session.get(Project, data["project_id"])
    if user.role != "admin" and (project is None or not user.team or project.team_id != user.team.id):
        return jsonify({"error": "Access denied"}), 403
    # Resolved after the shape is valid: an unknown id would otherwise reach the database as
    # a foreign-key violation (500) instead of a 400 (reachable here by an admin only).
    project = project or resolve_entity(db.session, Project, data["project_id"], "project_id")

    assignee_id = None
    if data.get("assignee_id") is not None:
        assignee = _assignee_for(data["assignee_id"], project)
        assignee_id = assignee.id

    parent_task_id = None
    if data.get("parent_task_id") is not None:
        parent = _parent_for(data["parent_task_id"], project)
        # Locked and re-read, as update_task does: a concurrent PUT that is turning this parent into a subtask
        # either finishes first (and the check below refuses) or waits for this commit. Unlocked, both pass and
        # the result is two levels of nesting.
        db.session.refresh(parent, with_for_update=True)
        _check_parent_task(parent, None, project)
        parent_task_id = parent.id

    task = Task(
        title=data["title"],
        description=data["description"],
        priority=data["priority"],
        status=data["status"],
        project_id=project.id,
        creator_id=user_id,
        assignee_id=assignee_id,
        due_date=data.get("due_date"),
        labels=data["labels"],
        parent_task_id=parent_task_id,
        # A task created already done is complete from the start; cycle-time analytics need the stamp.
        completed_at=utcnow() if data["status"] == "done" else None,
    )

    db.session.add(task)
    db.session.flush()  # assigns task.id without committing

    audit = AuditLog(
        user_id=user_id,
        action="created",
        entity_type="task",
        entity_id=task.id,
        changes={"title": task.title, "project_id": task.project_id},
        ip_address=request.remote_addr,
    )
    db.session.add(audit)
    db.session.commit()

    if task.assignee_id:
        _queue_assignment_email(task.id, task.assignee_id)
        _queue_webhook_task_assigned(task)

    response_body = task.to_dict()
    return jsonify(response_body), 201


@api_v1.route("/tasks/<int:task_id>", methods=["PUT"])
@jwt_or_api_key_required
def update_task(task_id):
    """
    Update a task
    ---
    tags:
      - Tasks
    security:
      - Bearer: []
      - ApiKeyAuth: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
      - name: If-Match
        in: header
        type: string
        required: false
        description: >
          The task's current ETag (from GET). A mismatch means something GET returns has changed since you read it:
          the task itself, or a value taken from another record (comments, attachments, the counts, total_minutes,
          project_name, the creator's or assignee's name).
      - name: body
        in: body
        schema:
          type: object
          properties:
            title:
              type: string
            description:
              type: string
            status:
              type: string
              description: A valid move only (forward one step, back one step, or reopen from done).
            priority:
              type: string
            assignee_id:
              type: integer
            labels:
              type: array
              items:
                type: string
            parent_task_id:
              type: integer
              description: Makes this task a subtask, or pass null to detach it from its parent.
    responses:
      200:
        description: Task updated
      412:
        description: >
          If-Match did not match the task's current ETag (also when only a comment, a count or a name changed)
      400:
        description: Validation error
      403:
        description: A read-scope API key, or the account is disabled
    """
    user, error_response = get_current_user_or_401(allow_api_key_scope="write")
    if error_response:
        return error_response

    user_id = user.id
    # Read without a lock first and answer an outsider before locking anything: a caller outside the
    # team must not hold the row for the length of their request while a team member's PUT waits.
    task = db.get_or_404(Task, task_id)

    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return not_found()

    # Row lock before the If-Match check, re-reading the row so the check sees the committed state: a
    # concurrent PUT cannot pass the same check and then overwrite this one's write. Released at commit.
    try:
        db.session.refresh(task, with_for_update=True)
    except InvalidRequestError:  # deleted since the read above
        return not_found()

    if if_match_mismatch(request, task, _etag_parts(task)):
        return jsonify({"error": "If-Match did not match the current version of this task"}), 412

    # Everything is validated before the task is touched, so a bad field late in the body
    # cannot leave it half-updated.
    data = load_body(TaskUpdate, partial=True)
    if data.get("assignee_id") is not None:
        assignee = _assignee_for(data["assignee_id"], task.project)
        data["assignee_id"] = assignee.id

    if data.get("parent_task_id") is not None:
        parent = _parent_for(data["parent_task_id"], task.project)
        # Lock the parent and re-read it, so its parent_task_id is the committed value. Two requests
        # that make each other the parent then serialise (one waits, or the database aborts one), and
        # the single-level subtask rule holds rather than being checked against stale rows.
        db.session.refresh(parent, with_for_update=True)
        _check_parent_task(parent, task, task.project)
        data["parent_task_id"] = parent.id

    if "status" in data:
        validate_status_transition(task.status, data["status"])

    changes = {}
    notify_assignee = None

    if "title" in data:
        changes["title"] = {"old": task.title, "new": data["title"]}
        task.title = data["title"]

    if "description" in data:
        task.description = data["description"]

    if "status" in data:
        old_status = task.status
        task.status = data["status"]
        changes["status"] = {"old": old_status, "new": data["status"]}

        if data["status"] == "done" and not task.completed_at:
            task.completed_at = utcnow()

    if "priority" in data:
        changes["priority"] = {"old": task.priority, "new": data["priority"]}
        task.priority = data["priority"]

    if "labels" in data:
        changes["labels"] = {"old": task.labels, "new": data["labels"]}
        task.labels = data["labels"]

    if "due_date" in data:
        old_due = task.due_date.isoformat() if task.due_date else None
        task.due_date = data["due_date"]
        new_due = task.due_date.isoformat() if task.due_date else None
        if old_due != new_due:
            changes["due_date"] = {"old": old_due, "new": new_due}

    if "parent_task_id" in data:
        changes["parent_task_id"] = {"old": task.parent_task_id, "new": data["parent_task_id"]}
        task.parent_task_id = data["parent_task_id"]

    if "assignee_id" in data:
        old_assignee = task.assignee_id
        task.assignee_id = data["assignee_id"]
        changes["assignee_id"] = {"old": old_assignee, "new": data["assignee_id"]}

        if data["assignee_id"] and data["assignee_id"] != old_assignee:
            notify_assignee = data["assignee_id"]

    db.session.flush()  # persist changes without committing

    audit = AuditLog(
        user_id=user_id,
        action="updated",
        entity_type="task",
        entity_id=task.id,
        changes=changes,
        ip_address=request.remote_addr,
    )
    db.session.add(audit)
    db.session.commit()

    if notify_assignee:
        _queue_assignment_email(task.id, notify_assignee)
        _queue_webhook_task_assigned(task)

    response = jsonify(task.to_dict())
    response.headers["ETag"] = compute_etag(task, _etag_parts(task))
    return response, 200


@api_v1.route("/tasks/<int:task_id>", methods=["DELETE"])
@jwt_required()
@role_required(["admin", "manager"])
def delete_task(task_id):
    """
    Delete a task (admin/manager only)
    ---
    tags:
      - Tasks
    security:
      - Bearer: []
    parameters:
      - name: task_id
        in: path
        type: integer
        required: true
    responses:
      200:
        description: Task deleted
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    user_id = user.id
    task = db.get_or_404(Task, task_id)

    # role_required already gate-kept admin/manager, but a manager may only act
    # within their own team — otherwise a manager of one team can delete another
    # team's tasks. Mirror the scoping used by get_task/update_task.
    if user.role != "admin" and (not user.team or task.project.team_id != user.team.id):
        return not_found()

    # Audit log before deletion
    audit = AuditLog(
        user_id=user_id,
        action="deleted",
        entity_type="task",
        entity_id=task.id,
        changes={"title": task.title},
        ip_address=request.remote_addr,
    )
    db.session.add(audit)

    # The attachment rows go with the task (cascade); their stored objects do not, so note the keys
    # first and remove the objects once the delete has committed.
    storage_keys = [attachment.storage_key for attachment in task.attachments]
    db.session.delete(task)
    db.session.commit()
    remove_objects(storage_keys, f"task {task_id} deleted")

    return jsonify({"message": "Task deleted successfully"}), 200
