"""
G3: export the caller's visible tasks as CSV or JSON, and import tasks from a CSV with
row-level errors (one bad row does not fail the rest).

Generated synchronously in the request, not via a Celery job with a storage-backed download
link: at today's data volumes (thousands of tasks per team, see loadtest/README.md) export
stays well under a second. An async job is deferred until real usage shows the synchronous
path is too slow — the same "don't build it until it's needed" call made for G2's outbox.
"""

import csv
import io
import json

from flask import Response, current_app, jsonify, request
from flask_jwt_extended import jwt_required
from marshmallow import ValidationError as SchemaValidationError

from ...extensions import db
from ...models.audit_log import AuditLog
from ...models.project import Project
from ...models.task import Task
from ...models.types import utcnow
from ...models.user import User
from ...schemas.tasks import TaskCreate
from ...utils.decorators import get_current_user_or_401, jwt_or_api_key_required
from . import api_v1
from .tasks import ASSIGNEE_REFUSED

EXPORT_FIELDS = [
    "id",
    "title",
    "description",
    "status",
    "priority",
    "project_id",
    "assignee_id",
    "due_date",
    "created_at",
]
MAX_EXPORT_ROWS = 5000
CSV_INVALID = "file is not valid CSV: malformed quoting, or a cell is larger than 131072 characters"
MAX_IMPORT_ROWS = 1000


def _visible_tasks(user):
    query = Task.query
    if user.role != "admin":
        team_project_ids = [p.id for p in user.team.projects] if user.team else []
        query = query.filter(Task.project_id.in_(team_project_ids))
    return query.order_by(Task.created_at.desc(), Task.id.desc()).limit(MAX_EXPORT_ROWS).all()


# Spreadsheet apps evaluate a cell starting with one of these as a formula (CWE-1236), so a task
# title such as =HYPERLINK(...) would run on the reader's machine. Prefixing a quote neutralises it.
_FORMULA_PREFIXES = ("=", "+", "-", "@")
# Some spreadsheet apps skip leading whitespace before deciding, so " =1+1" is as dangerous as "=1+1".
_LEADING_WHITESPACE = " " + chr(9) + chr(10) + chr(11) + chr(12) + chr(13)


def _escapable(value):
    """
    Whether export puts a quote in front of `value`: it starts (after any quotes and whitespace) with a formula
    character. Leading quotes are skipped so that a value that really starts with a quote, such as "'=1", is
    escaped too ("''=1"); otherwise import could not tell it from the escaped form of "=1".
    """
    return value.lstrip("'").lstrip(_LEADING_WHITESPACE).startswith(_FORMULA_PREFIXES)


def escape_cell(value):
    """The export form of a cell: a leading quote on anything a spreadsheet would run as a formula."""
    if isinstance(value, str) and _escapable(value):
        return "'" + value
    return value


def unescape_cell(value):
    """
    The inverse of escape_cell, so an exported file imports back to what was exported: one leading quote is
    removed, and only when what follows is itself something export would have escaped. Any other cell,
    including one that starts with a quote, is kept as it is.
    """
    if isinstance(value, str) and value.startswith("'") and _escapable(value[1:]):
        return value[1:]
    return value


def _row(task):
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description or "",
        "status": task.status,
        "priority": task.priority,
        "project_id": task.project_id,
        "assignee_id": task.assignee_id if task.assignee_id is not None else "",
        "due_date": task.due_date.isoformat() if task.due_date else "",
        "created_at": task.created_at.isoformat(),
    }


@api_v1.route("/tasks/export", methods=["GET"])
@jwt_or_api_key_required
def export_tasks():
    """
    Export the caller's visible tasks (team-scoped like GET /tasks; an admin sees every team),
    newest first, capped at MAX_EXPORT_ROWS. Accepts an X-Api-Key of "read" scope (G6) instead
    of a JWT.
    ---
    tags:
      - Export/Import
    security:
      - Bearer: []
      - ApiKeyAuth: []
    parameters:
      - name: format
        in: query
        type: string
        enum: [csv, json]
        default: csv
    responses:
      200:
        description: A CSV or JSON file of the caller's visible tasks
      400:
        description: format is not csv or json
      403:
        description: The account is disabled
    """
    user, error_response = get_current_user_or_401(allow_api_key_scope="read")
    if error_response:
        return error_response

    fmt = (request.args.get("format") or "csv").strip().lower()
    if fmt not in ("csv", "json"):
        return jsonify({"error": "format must be 'csv' or 'json'"}), 400

    rows = [_row(task) for task in _visible_tasks(user)]

    if fmt == "json":
        return Response(
            json.dumps(rows, default=str),
            mimetype="application/json",
            headers={"Content-Disposition": "attachment; filename=tasks.json"},
        )

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_FIELDS)
    writer.writeheader()
    writer.writerows([{key: escape_cell(value) for key, value in row.items()} for row in rows])
    return Response(
        buffer.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=tasks.csv"}
    )


def _first_error_message(exc):
    for messages in exc.messages.values():
        return messages[0] if isinstance(messages, list) else str(messages)
    return "invalid row"


@api_v1.route("/tasks/import", methods=["POST"])
@jwt_required()
def import_tasks():
    """
    Import tasks from a CSV file (multipart/form-data, field "file"): columns title and
    project_id required, description/priority/status/assignee_id/due_date optional, the same
    validation as POST /tasks. Each row is validated and created independently and team-scoped
    the same way as POST /tasks — one bad or out-of-scope row does not fail the rest, and the
    response lists every row's outcome.
    ---
    tags:
      - Export/Import
    security:
      - Bearer: []
    parameters:
      - name: file
        in: formData
        type: file
        required: true
    responses:
      200:
        description: Per-row outcome (created and errors)
      400:
        description: No file, undecodable file, or too many rows
    """
    user, error_response = get_current_user_or_401()
    if error_response:
        return error_response

    upload = request.files.get("file")
    if upload is None or upload.filename == "":
        return jsonify({"error": "file is required"}), 400

    try:
        text = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return jsonify({"error": "file must be UTF-8 text"}), 400

    try:
        rows = list(csv.DictReader(io.StringIO(text)))
    except csv.Error as exc:
        # A cell past the parser's field size limit (131072 characters) or a malformed quote.
        # The parser's own text names its internals; the client gets a fixed message and the detail is logged.
        current_app.logger.info("CSV import rejected: %s", exc)
        return jsonify({"error": CSV_INVALID}), 400
    if len(rows) > MAX_IMPORT_ROWS:
        return jsonify({"error": f"at most {MAX_IMPORT_ROWS} rows per import, got {len(rows)}"}), 400

    created, errors, project_cache = [], [], {}

    for line_number, raw_row in enumerate(rows, start=2):  # the header is row 1
        try:
            # The export puts a quote in front of formula-like cells; take it off again (see unescape_cell).
            data = TaskCreate().load({k: unescape_cell(v) for k, v in raw_row.items() if v not in (None, "")})
        except SchemaValidationError as exc:
            errors.append({"row": line_number, "error": _first_error_message(exc)})
            continue

        project_id = data["project_id"]
        if project_id not in project_cache:
            project_cache[project_id] = db.session.get(Project, project_id)
        project = project_cache[project_id]
        # A project that does not exist reads the same as one on another team, so row errors
        # do not reveal which project ids exist.
        if user.role != "admin" and (project is None or not user.team or project.team_id != user.team.id):
            errors.append({"row": line_number, "error": "Access denied"})
            continue
        if project is None:
            errors.append({"row": line_number, "error": f"project_id {project_id} does not exist"})
            continue

        assignee_id = None
        if data.get("assignee_id") is not None:
            assignee = db.session.get(User, data["assignee_id"])
            if assignee is None or assignee.team_id != project.team_id or not assignee.is_active:
                errors.append({"row": line_number, "error": ASSIGNEE_REFUSED})
                continue
            assignee_id = assignee.id

        task = Task(
            title=data["title"],
            description=data["description"],
            priority=data["priority"],
            status=data["status"],
            project_id=project.id,
            creator_id=user.id,
            assignee_id=assignee_id,
            due_date=data.get("due_date"),
            completed_at=utcnow() if data["status"] == "done" else None,
        )
        db.session.add(task)
        db.session.flush()  # assigns task.id without committing
        db.session.add(
            AuditLog(
                user_id=user.id,
                action="created",
                entity_type="task",
                entity_id=task.id,
                changes={"title": task.title, "project_id": task.project_id, "source": "import"},
                ip_address=request.remote_addr,
            )
        )
        created.append({"row": line_number, "id": task.id, "title": task.title})

    db.session.commit()

    return (
        jsonify({"created": created, "errors": errors, "created_count": len(created), "error_count": len(errors)}),
        200,
    )
